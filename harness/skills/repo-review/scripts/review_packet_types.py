#!/usr/bin/env python3
"""review_packet_types.py — immutable packet records, recording transport, and partitioning.

Stdlib-only. Re-exports filesystem/git helpers, enforces immutable packet fields,
binds pinned root identity and uncapped tree manifests in digests (without leaking
local dev/ino numbers to reviewers), accounts for nested-project areas, and enforces
strict per-partition budgets including cross-module excerpt UTF-8 byte sizes.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

import review_packet_checks as rpc
import review_packet_fs as rpf
import review_packet_git as rpg
import review_packet_policy as rpp

DEFAULT_CROSS_MODULE_EXCERPT_BYTES = 600


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def compute_snapshot_digest(
    *, is_git: bool, head_commit: str | None, file_hashes: Mapping[str, str],
    observed_relpaths: Sequence[str], git_error: str | None,
    root_dev_ino: tuple[int, int] = (0, 0), tree_manifest_digest: str = "",
    tree_entry_count: int = 0, walk_error: str | None = None,
    branch: str | None = None, dirty: bool = False,
    untracked_files: Sequence[str] = (), git_status_digest: str = "",
) -> str:
    return sha256_bytes(canonical_json_bytes({
        "is_git": is_git, "head_commit": head_commit, "branch": branch, "dirty": dirty,
        "untracked_files": list(untracked_files), "git_status_digest": git_status_digest,
        "file_hashes": dict(sorted(file_hashes.items())), "observed_relpaths": list(observed_relpaths),
        "git_error": git_error, "root_dev_ino": [int(root_dev_ino[0]), int(root_dev_ino[1])],
        "tree_manifest_digest": tree_manifest_digest, "tree_entry_count": int(tree_entry_count),
        "walk_error": walk_error,
    }))


def compute_packet_digest(packet: EvidencePacket) -> str:
    body = {
        "schema_version": packet.schema_version,
        "target_root": packet.target_root,
        "root_dev_ino": [int(packet.revision.root_dev_ino[0]), int(packet.revision.root_dev_ino[1])],
        "trust_mode": packet.trust_mode,
        "selection_mode": packet.selection_mode,
        "shared_thinking_level": packet.shared_thinking_level,
        "recipients": [r.to_dict() for r in packet.recipients],
        "revision": packet.revision.to_dict(),
        "checks": [c.to_dict() for c in packet.checks],
        "user_cases": [u.to_dict() for u in packet.user_cases],
        "areas": [a.to_dict() for a in packet.areas],
        "dimensions": [d.to_dict() for d in packet.dimensions],
        "files": [f.to_dict() for f in packet.files],
        "partitions": [p.to_dict() for p in packet.partitions],
        "truncations": [t.to_dict() for t in packet.truncations],
        "omissions": [o.to_dict() for o in packet.omissions],
        "unavailable_proof": [dict(u) for u in packet.unavailable_proof],
        "max_files": packet.max_files,
    }
    return sha256_bytes(canonical_json_bytes(body))


GitSnapshot = rpg.GitSnapshot
PrivateWorkspace = rpf.PrivateWorkspace
resolve_safe_executable = rpf.resolve_safe_executable
run_git_isolated = rpg.run_git_isolated
run_git_isolated_result = rpg.run_git_isolated_result
git_status_snapshot = rpg.git_status_snapshot
read_regular_file_bytes = rpf.read_regular_file_bytes


class ReviewTransport(Protocol):
    def send(self, recipient: RecipientBinding, payload_bytes: bytes) -> None: ...


@dataclass(frozen=True)
class BoundFile:
    rel_path: str
    area: str
    sha256: str
    original_bytes: int
    included_bytes: int
    truncated: bool
    is_untracked: bool
    untrusted_data: bool
    content: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OmissionRecord:
    path: str
    category: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TruncationRecord:
    path: str
    original_bytes: int
    included_bytes: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CrossModuleExample:
    area: str
    path: str
    untrusted_data: bool
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AreaCoverage:
    area: str
    total_files: int
    included_files: int
    omitted_files: int
    truncated_files: int
    partition_index: int
    partition_indices: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AreaPartition:
    index: int
    areas: tuple[str, ...]
    file_paths: tuple[str, ...]
    total_bytes: int
    cross_module_examples: tuple[CrossModuleExample, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "areas": list(self.areas),
            "file_paths": list(self.file_paths),
            "total_bytes": self.total_bytes,
            "cross_module_examples": [ex.to_dict() for ex in self.cross_module_examples],
        }

    def metadata_dict(self) -> dict[str, Any]:
        """Partition metadata without raw repository excerpt text."""
        return {
            "index": self.index,
            "areas": list(self.areas),
            "file_paths": list(self.file_paths),
            "total_bytes": self.total_bytes,
            "cross_module_example_refs": [
                {"area": ex.area, "path": ex.path} for ex in self.cross_module_examples
            ],
        }


@dataclass(frozen=True)
class RevisionBinding:
    is_git: bool
    head_commit: str | None
    head_short: str | None
    branch: str | None
    dirty: bool
    untracked_files: tuple[str, ...]
    nested_projects: tuple[str, ...]
    file_hashes: Mapping[str, str]
    snapshot_digest: str
    observed_relpaths: tuple[str, ...] = ()
    git_error: str | None = None
    root_dev_ino: tuple[int, int] = (0, 0)
    tree_manifest_digest: str = ""
    tree_entry_count: int = 0
    walk_error: str | None = None
    git_status_digest: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "file_hashes", MappingProxyType(dict(self.file_hashes)))

    def to_dict(self) -> dict[str, Any]:
        """Serialize revision metadata for reviewers without exposing local host dev/ino."""
        return {
            "is_git": self.is_git,
            "head_commit": self.head_commit,
            "head_short": self.head_short,
            "branch": self.branch,
            "dirty": self.dirty,
            "untracked_files": list(self.untracked_files),
            "nested_projects": list(self.nested_projects),
            "file_hashes": dict(self.file_hashes),
            "observed_relpaths": list(self.observed_relpaths),
            "git_error": self.git_error,
            "tree_manifest_digest": self.tree_manifest_digest,
            "tree_entry_count": self.tree_entry_count,
            "walk_error": self.walk_error,
            "git_status_digest": self.git_status_digest,
            "snapshot_digest": self.snapshot_digest,
        }


@dataclass(frozen=True)
class RecipientBinding:
    position: int
    destination_provider: str
    canonical_model_id: str
    display_name: str
    client: str
    account_boundary: str
    thinking_level: str | None
    preserves_host_settings: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EvidencePacket:
    schema_version: str
    target_root: str
    trust_mode: str
    selection_mode: str
    shared_thinking_level: str | None
    recipients: tuple[RecipientBinding, ...]
    revision: RevisionBinding
    inventory: dict[str, Any]
    checks: tuple[rpc.CheckResult, ...]
    user_cases: tuple[rpc.UserCaseRecord, ...]
    areas: tuple[AreaCoverage, ...]
    dimensions: tuple[rpc.DimensionCoverage, ...]
    files: tuple[BoundFile, ...]
    partitions: tuple[AreaPartition, ...]
    truncations: tuple[TruncationRecord, ...]
    omissions: tuple[OmissionRecord, ...]
    unavailable_proof: tuple[Mapping[str, str], ...]
    packet_digest: str
    max_files: int = 10_000

    def __post_init__(self) -> None:
        frozen_unavail = tuple(MappingProxyType(dict(item)) for item in self.unavailable_proof)
        object.__setattr__(self, "unavailable_proof", frozen_unavail)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "target_root": self.target_root,
            "root_dev_ino": [int(self.revision.root_dev_ino[0]), int(self.revision.root_dev_ino[1])],
            "trust_mode": self.trust_mode,
            "selection_mode": self.selection_mode,
            "shared_thinking_level": self.shared_thinking_level,
            "recipients": [r.to_dict() for r in self.recipients],
            "revision": self.revision.to_dict(),
            "inventory": self.inventory,
            "checks": [c.to_dict() for c in self.checks],
            "user_cases": [u.to_dict() for u in self.user_cases],
            "areas": [a.to_dict() for a in self.areas],
            "dimensions": [d.to_dict() for d in self.dimensions],
            "files": [f.to_dict() for f in self.files],
            "partitions": [p.to_dict() for p in self.partitions],
            "truncations": [t.to_dict() for t in self.truncations],
            "omissions": [o.to_dict() for o in self.omissions],
            "unavailable_proof": [dict(u) for u in self.unavailable_proof],
            "max_files": self.max_files,
            "packet_digest": self.packet_digest,
        }


@dataclass(frozen=True)
class IntegrityCheckResult:
    ok: bool
    reason: str
    changed_paths: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliveryDecision:
    position: int
    destination_provider: str
    canonical_model_id: str
    allowed: bool
    bytes_sent: int
    reason: str
    opt_in_used: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DispatchReport:
    packet_digest: str
    snapshot_digest: str
    decisions: tuple[DeliveryDecision, ...]
    temp_cleaned: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "packet_digest": self.packet_digest,
            "snapshot_digest": self.snapshot_digest,
            "decisions": [d.to_dict() for d in self.decisions],
            "temp_cleaned": self.temp_cleaned,
        }


@dataclass(frozen=True)
class TransportDelivery:
    destination_provider: str
    canonical_model_id: str
    payload_bytes: bytes
    byte_count: int


class RecordingTransport:
    """In-memory transport that records exact outbound bytes per recipient."""

    def __init__(self) -> None:
        self.deliveries: list[TransportDelivery] = []

    def send(self, recipient: RecipientBinding, payload_bytes: bytes) -> None:
        self.deliveries.append(
            TransportDelivery(
                destination_provider=recipient.destination_provider,
                canonical_model_id=recipient.canonical_model_id,
                payload_bytes=bytes(payload_bytes),
                byte_count=len(payload_bytes),
            )
        )

    def bytes_for_provider(self, provider: str) -> int:
        return sum(d.byte_count for d in self.deliveries if d.destination_provider == provider)

    def total_bytes(self) -> int:
        return sum(d.byte_count for d in self.deliveries)


def area_for_relpath(rel_path: str, nested_projects: Sequence[str] = ()) -> str:
    posix = rpp.normalize_relpath(rel_path)
    for proj in sorted(nested_projects, key=len, reverse=True):
        norm_proj = rpp.normalize_relpath(proj)
        if norm_proj and (posix == norm_proj or posix.startswith(norm_proj + "/")):
            return norm_proj
    parts = [p for p in posix.split("/") if p]
    return parts[0] if len(parts) > 1 else "(root)"


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, int]:
    if max_bytes <= 0:
        return "", 0
    raw = text.encode("utf-8")[:max_bytes]
    trimmed = raw.decode("utf-8", errors="ignore")
    return trimmed, len(trimmed.encode("utf-8"))


def _attach_cross_module_examples(
    partitions: Sequence[AreaPartition],
    all_area_names: Sequence[str],
    by_area: dict[str, list[BoundFile]],
    partition_byte_budget: int,
) -> tuple[AreaPartition, ...]:
    final: list[AreaPartition] = []
    for part in partitions:
        part_set = set(part.areas)
        examples: list[CrossModuleExample] = []
        used = part.total_bytes
        for other in all_area_names:
            remaining = partition_byte_budget - used
            if remaining <= 0:
                break
            if other in part_set or not by_area.get(other):
                continue
            sample = by_area[other][0]
            cap = min(DEFAULT_CROSS_MODULE_EXCERPT_BYTES, remaining)
            excerpt, ex_bytes = _truncate_utf8(sample.content, cap)
            if ex_bytes <= 0:
                continue
            examples.append(
                CrossModuleExample(
                    area=other,
                    path=sample.rel_path,
                    untrusted_data=True,
                    excerpt=excerpt,
                )
            )
            used += ex_bytes
            if len(examples) >= 3:
                break
        final.append(
            AreaPartition(part.index, part.areas, part.file_paths, used, tuple(examples))
        )
    return tuple(final)


def _partition_files_by_budget(
    all_areas: Sequence[str],
    by_area: dict[str, list[BoundFile]],
    partition_byte_budget: int,
) -> tuple[list[AreaPartition], dict[str, list[int]]]:
    partitions: list[AreaPartition] = []
    area_to_parts: dict[str, list[int]] = defaultdict(list)
    cur_areas: list[str] = []
    cur_files: list[str] = []
    cur_bytes = 0

    def _flush() -> None:
        nonlocal cur_areas, cur_files, cur_bytes
        if not cur_areas:
            return
        idx = len(partitions)
        for a in cur_areas:
            if idx not in area_to_parts[a]:
                area_to_parts[a].append(idx)
        partitions.append(AreaPartition(idx, tuple(cur_areas), tuple(cur_files), cur_bytes, ()))
        cur_areas, cur_files, cur_bytes = [], [], 0

    for area in all_areas:
        files_in_area = by_area.get(area, [])
        if not files_in_area:
            if area not in cur_areas:
                cur_areas.append(area)
            continue
        for bf in files_in_area:
            if cur_files and (cur_bytes + bf.included_bytes > partition_byte_budget):
                _flush()
            if area not in cur_areas:
                cur_areas.append(area)
            cur_files.append(bf.rel_path)
            cur_bytes += bf.included_bytes
    _flush()
    return partitions, area_to_parts


def build_partitions_and_areas(
    bound: Sequence[BoundFile],
    omissions: Sequence[OmissionRecord],
    inventory: dict[str, Any],
    *,
    partition_byte_budget: int,
    nested_projects: Sequence[str] = (),
) -> tuple[tuple[AreaPartition, ...], tuple[AreaCoverage, ...]]:
    by_area: dict[str, list[BoundFile]] = defaultdict(list)
    for bf in bound:
        by_area[bf.area].append(bf)
    omitted_by_area: dict[str, int] = defaultdict(int)
    for om in omissions:
        omitted_by_area[area_for_relpath(om.path, nested_projects)] += 1

    all_areas = sorted(
        set(by_area)
        | set(omitted_by_area)
        | {rpp.normalize_relpath(p) for p in nested_projects if rpp.normalize_relpath(p)}
        | {m["module"] for m in inventory.get("repo", {}).get("top_level_modules", [])}
    )
    partitions, area_to_parts = _partition_files_by_budget(all_areas, by_area, partition_byte_budget)
    final_parts = _attach_cross_module_examples(partitions, all_areas, by_area, partition_byte_budget)
    area_cov = tuple(
        AreaCoverage(
            area=a,
            total_files=len(by_area.get(a, [])) + omitted_by_area.get(a, 0),
            included_files=len(by_area.get(a, [])),
            omitted_files=omitted_by_area.get(a, 0),
            truncated_files=sum(1 for f in by_area.get(a, []) if f.truncated),
            partition_index=area_to_parts[a][0] if area_to_parts[a] else 0,
            partition_indices=tuple(area_to_parts[a]),
        )
        for a in all_areas
    )
    return final_parts, area_cov
