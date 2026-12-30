"""Frozen data contract and 7-state lifecycle model for Plan Board (stdlib only)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import Enum
import json
from typing import Any


class LifecycleState(str, Enum):
    """Seven plan lifecycle states in strict precedence order."""

    CLOSED = "closed"
    NEEDS_CLOSEOUT = "needs_closeout"
    IN_FLIGHT = "in_flight"
    HARDEN_BLOCKED = "harden_blocked"
    HARDEN_STALE = "harden_stale"
    UNHARDENED = "unhardened"
    READY = "ready"


LIFECYCLE_PRECEDENCE: tuple[LifecycleState, ...] = tuple(LifecycleState)
_PRECEDENCE_INDEX: dict[LifecycleState, int] = {s: i for i, s in enumerate(LIFECYCLE_PRECEDENCE)}


def lifecycle_rank(state: LifecycleState) -> int:
    """Return strict precedence index (0 = highest precedence: CLOSED)."""
    return _PRECEDENCE_INDEX[state]


def _opt_str(v: Any) -> str | None:
    return v if isinstance(v, str) else None

def _opt_int(v: Any) -> int | None:
    return None if isinstance(v, bool) else (v if isinstance(v, int) else None)

def _opt_str_list(v: Any) -> list[str] | None:
    return [str(x) for x in v] if isinstance(v, list) else None

def _serialize(v: Any) -> Any:
    if isinstance(v, Enum):
        return v.value
    if hasattr(v, "to_dict"):
        return v.to_dict()
    if isinstance(v, list):
        return [_serialize(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _serialize(x) for k, x in sorted(v.items())}
    return v

def _dc_to_dict(obj: Any) -> dict[str, Any]:
    return {f.name: _serialize(getattr(obj, f.name)) for f in fields(obj)}


class _RecordMixin:
    def to_dict(self) -> dict[str, Any]:
        return _dc_to_dict(self)


@dataclass(frozen=True)
class RepoInfo(_RecordMixin):
    """Canonical identity of a discovered repository (even with zero plans)."""

    canonical_primary_repo_root: str
    repo_id: str
    common_dir: str | None = None
    is_git: bool = True

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> RepoInfo:
        return cls(str(d["canonical_primary_repo_root"]), str(d["repo_id"]), _opt_str(d.get("common_dir")), bool(d.get("is_git", True)))


@dataclass
class HardeningInfo(_RecordMixin):
    """Hardening readiness metadata from spec.json or PLAN-HARDEN-SUMMARY.md."""

    state: str = "unhardened"
    source: str = "none"
    blockers_remaining: int = 0
    recommend_exit_now: bool = False
    timestamp: str | None = None
    mode: str | None = None
    spec_sha256: str | None = None
    hardenings_applied: int | None = None
    verify_outcome: str | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> HardeningInfo:
        return cls(
            state=str(d.get("state", "unhardened")), source=str(d.get("source", "none")),
            blockers_remaining=int(d.get("blockers_remaining", 0)), recommend_exit_now=bool(d.get("recommend_exit_now", False)),
            timestamp=_opt_str(d.get("timestamp")), mode=_opt_str(d.get("mode")), spec_sha256=_opt_str(d.get("spec_sha256")),
            hardenings_applied=_opt_int(d.get("hardenings_applied")), verify_outcome=_opt_str(d.get("verify_outcome")),
        )


@dataclass
class LandInfo(_RecordMixin):
    """Land and finish runtime state from <git-common-dir>/plan-state/<slug>/."""

    state: str | None = None
    default_branch: str | None = None
    base_branch: str | None = None
    remote: str | None = None
    branch: str | None = None
    landed_sha: str | None = None
    landed_base: str | None = None
    finished_at: str | None = None
    has_land_record: bool = False
    has_finish_record: bool = False
    land_unreadable: bool = False
    finish_unreadable: bool = False
    updated_at: str | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> LandInfo:
        return cls(
            state=_opt_str(d.get("state")), default_branch=_opt_str(d.get("default_branch")),
            base_branch=_opt_str(d.get("base_branch")), remote=_opt_str(d.get("remote")),
            branch=_opt_str(d.get("branch")), landed_sha=_opt_str(d.get("landed_sha")),
            landed_base=_opt_str(d.get("landed_base")), finished_at=_opt_str(d.get("finished_at")),
            has_land_record=bool(d.get("has_land_record", False)), has_finish_record=bool(d.get("has_finish_record", False)),
            land_unreadable=bool(d.get("land_unreadable", False)), finish_unreadable=bool(d.get("finish_unreadable", False)),
            updated_at=_opt_str(d.get("updated_at")),
        )


@dataclass
class PlanRecord(_RecordMixin):
    """Canonical collected state for one deduplicated plan."""

    slug: str
    plan_dir: str
    canonical_primary_repo_root: str
    repo_id: str
    lifecycle_state: LifecycleState
    title: str = ""
    priority: str = "P2"
    created: str = ""
    total_sessions: int = 0
    done_sessions: int = 0
    session_statuses: dict[str, str] = field(default_factory=dict)
    touches: list[Any] = field(default_factory=list)
    target_repos: list[str] | None = None
    depends_on_plans: list[str] | None = None
    worktree_name: str | None = None
    primary_plan_dir: str | None = None
    isolated_worktree_path: str | None = None
    copy_paths: list[str] = field(default_factory=list)
    common_dir: str | None = None
    harden_stale_warning: bool = False
    relations_unreadable: bool = False
    hardening: HardeningInfo | None = None
    land: LandInfo | None = None
    close_reason: str | None = None
    warnings: list[str] = field(default_factory=list)
    mtime_ns: int = 0
    lock_active: bool = False
    lock_info: dict[str, Any] | None = None
    halt_set: bool = False
    verified_target_roots: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> PlanRecord:
        h, ld, lk, st = d.get("hardening"), d.get("land"), d.get("lock_info"), d.get("session_statuses")
        return cls(
            slug=str(d["slug"]), plan_dir=str(d["plan_dir"]),
            canonical_primary_repo_root=str(d["canonical_primary_repo_root"]), repo_id=str(d["repo_id"]),
            lifecycle_state=LifecycleState(str(d["lifecycle_state"])), title=str(d.get("title", "")),
            priority=str(d.get("priority", "P2")), created=str(d.get("created", "")),
            total_sessions=int(d.get("total_sessions", 0)), done_sessions=int(d.get("done_sessions", 0)),
            session_statuses={str(k): str(v) for k, v in st.items()} if isinstance(st, Mapping) else {},
            touches=list(d.get("touches", [])) if isinstance(d.get("touches"), list) else [],
            target_repos=_opt_str_list(d.get("target_repos")), depends_on_plans=_opt_str_list(d.get("depends_on_plans")),
            verified_target_roots=_opt_str_list(d.get("verified_target_roots")) or [],
            worktree_name=_opt_str(d.get("worktree_name")), primary_plan_dir=_opt_str(d.get("primary_plan_dir")),
            isolated_worktree_path=_opt_str(d.get("isolated_worktree_path")),
            copy_paths=[str(p) for p in d.get("copy_paths", [])], common_dir=_opt_str(d.get("common_dir")),
            harden_stale_warning=bool(d.get("harden_stale_warning", False)),
            relations_unreadable=bool(d.get("relations_unreadable", False)),
            hardening=HardeningInfo.from_dict(h) if isinstance(h, Mapping) else None,
            land=LandInfo.from_dict(ld) if isinstance(ld, Mapping) else None,
            close_reason=_opt_str(d.get("close_reason")), warnings=[str(w) for w in d.get("warnings", [])],
            mtime_ns=int(d.get("mtime_ns", 0)), lock_active=bool(d.get("lock_active", False)),
            lock_info=dict(lk) if isinstance(lk, Mapping) else None, halt_set=bool(d.get("halt_set", False)),
        )


@dataclass(frozen=True)
class ConflictEdge(_RecordMixin):
    """Directed dependency or undirected file/repo conflict between plans."""

    source_key: str
    target_key: str
    kind: str
    detail: str = ""
    directed: bool = False

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> ConflictEdge:
        return cls(str(d["source_key"]), str(d["target_key"]), str(d["kind"]), str(d.get("detail", "")), bool(d.get("directed", False)))


@dataclass
class WaveGroup(_RecordMixin):
    """One scheduled parallel execution wave (public type for BoardSnapshot.waves)."""

    wave_number: int
    label: str
    plan_keys: list[str] = field(default_factory=list)
    blockers: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> WaveGroup:
        raw_b = d.get("blockers")
        blockers = {str(k): [str(x) for x in v] for k, v in raw_b.items() if isinstance(v, list)} if isinstance(raw_b, Mapping) else {}
        return cls(int(d["wave_number"]), str(d["label"]), [str(k) for k in d.get("plan_keys", [])], blockers)


@dataclass
class BoardSnapshot(_RecordMixin):
    """Complete deterministic snapshot of discovered repos, plans, and waves."""

    generated_at: str
    repos: list[RepoInfo] = field(default_factory=list)
    plans: list[PlanRecord] = field(default_factory=list)
    waves: list[WaveGroup] = field(default_factory=list)
    conflicts: list[ConflictEdge] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    scheduling_unsafe: bool = False
    schema_version: int = 1

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> BoardSnapshot:
        return cls(
            generated_at=str(d.get("generated_at", "")), repos=[RepoInfo.from_dict(r) for r in d.get("repos", [])],
            plans=[PlanRecord.from_dict(p) for p in d.get("plans", [])], waves=[WaveGroup.from_dict(w) for w in d.get("waves", [])],
            conflicts=[ConflictEdge.from_dict(c) for c in d.get("conflicts", [])],
            diagnostics=[str(x) for x in d.get("diagnostics", [])],
            scheduling_unsafe=bool(d.get("scheduling_unsafe", False)), schema_version=int(d.get("schema_version", 1)),
        )


def to_deterministic_json(obj: Any) -> str:
    """Serialize a model record or plain mapping to deterministic UTF-8 JSON."""
    payload = obj.to_dict() if hasattr(obj, "to_dict") else obj
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
