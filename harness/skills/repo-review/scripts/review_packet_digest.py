#!/usr/bin/env python3
"""review_packet_digest.py — canonical digest recalculation for saved EvidencePacket dicts.

Stdlib-only. Recomputes both snapshot_digest and packet_digest from the actual
serialized fields of a saved EvidencePacket dictionary so tampering with checks,
files, revision metadata, or omissions under a stale stored digest is always rejected.
"""
from __future__ import annotations

from typing import Any, Mapping

import review_packet_types as rpt

_SNAPSHOT_REQUIRED_KEYS: tuple[str, ...] = (
    "is_git",
    "head_commit",
    "branch",
    "dirty",
    "untracked_files",
    "git_status_digest",
    "file_hashes",
    "observed_relpaths",
    "git_error",
    "tree_manifest_digest",
    "tree_entry_count",
    "walk_error",
)

_PACKET_REQUIRED_KEYS: tuple[str, ...] = (
    "schema_version",
    "target_root",
    "root_dev_ino",
    "trust_mode",
    "selection_mode",
    "shared_thinking_level",
    "recipients",
    "revision",
    "checks",
    "user_cases",
    "areas",
    "dimensions",
    "files",
    "partitions",
    "truncations",
    "omissions",
    "unavailable_proof",
    "max_files",
)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _parse_root_dev_ino(packet_dict: Mapping[str, Any]) -> tuple[int, int]:
    raw = packet_dict.get("root_dev_ino")
    if not isinstance(raw, (list, tuple)) or len(raw) != 2 or not (_is_int(raw[0]) and _is_int(raw[1])):
        raise ValueError("snapshot_digest_mismatch: missing or invalid root_dev_ino")
    return (int(raw[0]), int(raw[1]))


def compute_snapshot_digest_from_dict(packet_dict: Mapping[str, Any]) -> str:
    """Recompute snapshot_digest strictly from a serialized EvidencePacket dict."""
    rev = packet_dict.get("revision")
    if not isinstance(rev, Mapping):
        raise ValueError("snapshot_digest_mismatch: missing revision object")
    missing = [k for k in _SNAPSHOT_REQUIRED_KEYS if k not in rev]
    if missing:
        raise ValueError(f"snapshot_digest_mismatch: revision missing digest input(s): {missing}")
    root_dev_ino = _parse_root_dev_ino(packet_dict)
    if not isinstance(rev["is_git"], bool) or not isinstance(rev["dirty"], bool):
        raise ValueError("snapshot_digest_mismatch: invalid revision boolean field")
    if not isinstance(rev["file_hashes"], Mapping):
        raise ValueError("snapshot_digest_mismatch: invalid revision file_hashes")
    if not isinstance(rev["untracked_files"], (list, tuple)) or not isinstance(rev["observed_relpaths"], (list, tuple)):
        raise ValueError("snapshot_digest_mismatch: invalid revision path list")
    if not _is_int(rev["tree_entry_count"]):
        raise ValueError("snapshot_digest_mismatch: invalid revision tree_entry_count")
    return rpt.compute_snapshot_digest(
        is_git=rev["is_git"],
        head_commit=rev["head_commit"],
        file_hashes=rev["file_hashes"],
        observed_relpaths=rev["observed_relpaths"],
        git_error=rev["git_error"],
        root_dev_ino=root_dev_ino,
        tree_manifest_digest=rev["tree_manifest_digest"],
        tree_entry_count=int(rev["tree_entry_count"]),
        walk_error=rev["walk_error"],
        branch=rev["branch"],
        dirty=rev["dirty"],
        untracked_files=rev["untracked_files"],
        git_status_digest=rev["git_status_digest"],
    )


def compute_packet_digest_from_dict(packet_dict: Mapping[str, Any]) -> str:
    """Recompute packet_digest strictly from a serialized EvidencePacket dict."""
    missing = [k for k in _PACKET_REQUIRED_KEYS if k not in packet_dict]
    if missing:
        raise ValueError(f"packet_digest_mismatch: packet missing digest input(s): {missing}")
    root_dev_ino = _parse_root_dev_ino(packet_dict)
    max_files = packet_dict["max_files"]
    if not _is_int(max_files):
        raise ValueError("packet_digest_mismatch: invalid max_files")
    rev = packet_dict["revision"]
    if not isinstance(rev, Mapping):
        raise ValueError("packet_digest_mismatch: invalid revision object")
    body = {
        "schema_version": packet_dict["schema_version"],
        "target_root": packet_dict["target_root"],
        "root_dev_ino": [root_dev_ino[0], root_dev_ino[1]],
        "trust_mode": packet_dict["trust_mode"],
        "selection_mode": packet_dict["selection_mode"],
        "shared_thinking_level": packet_dict["shared_thinking_level"],
        "recipients": packet_dict["recipients"],
        "revision": dict(rev),
        "checks": packet_dict["checks"],
        "user_cases": packet_dict["user_cases"],
        "areas": packet_dict["areas"],
        "dimensions": packet_dict["dimensions"],
        "files": packet_dict["files"],
        "partitions": packet_dict["partitions"],
        "truncations": packet_dict["truncations"],
        "omissions": packet_dict["omissions"],
        "unavailable_proof": packet_dict["unavailable_proof"],
        "max_files": int(max_files),
    }
    return rpt.sha256_bytes(rpt.canonical_json_bytes(body))


def verify_saved_packet_digests(packet_dict: Mapping[str, Any]) -> tuple[str, str]:
    """Recompute and verify both snapshot_digest and packet_digest of a saved packet dict."""
    raw_pkt = packet_dict.get("packet_digest")
    pkt_digest = raw_pkt.strip() if isinstance(raw_pkt, str) and raw_pkt.strip() else None
    if pkt_digest is None:
        raise ValueError("packet_digest_mismatch: missing stored packet_digest")
    raw_rev = packet_dict.get("revision")
    rev: Mapping[str, Any] = raw_rev if isinstance(raw_rev, Mapping) else {}
    raw_snap = rev.get("snapshot_digest")
    snap_digest = raw_snap.strip() if isinstance(raw_snap, str) and raw_snap.strip() else None
    if snap_digest is None:
        raise ValueError("snapshot_digest_mismatch: missing stored snapshot_digest")

    recomputed_snap = compute_snapshot_digest_from_dict(packet_dict)
    if recomputed_snap != snap_digest:
        raise ValueError(
            f"snapshot_digest_mismatch: stored={snap_digest!r} recomputed={recomputed_snap!r}"
        )
    recomputed_pkt = compute_packet_digest_from_dict(packet_dict)
    if recomputed_pkt != pkt_digest:
        raise ValueError(
            f"packet_digest_mismatch: stored={pkt_digest!r} recomputed={recomputed_pkt!r}"
        )
    return recomputed_pkt, recomputed_snap
