#!/usr/bin/env python3
"""review_findings_validate.py — response validation, hostile-content filtering, and source checks.

Stdlib-only. Validates reviewer JSON shapes, rejects hostile instructions,
out-of-bounds paths, and invented checks, and verifies cited source locations
against the pinned target repository without ever executing reviewer strings.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

import review_findings_checks as rfchk
import review_findings_source as rfsrc
import review_findings_types as rft
import review_packet_digest as rpd
import review_packet_fs as rpf
import review_packet_policy as rpp

_MAX_SOURCE_FILE_BYTES = rfsrc.MAX_SOURCE_FILE_BYTES
_MAX_STREAM_SOURCE_BYTES = rfsrc.MAX_STREAM_SOURCE_BYTES
_EXECUTED_STATUSES = rfchk.EXECUTED_STATUSES
_CONCLUSIVE_CHECK_STATUSES = rfchk.CONCLUSIVE_CHECK_STATUSES
parse_check_tokens = rfchk.parse_check_tokens
build_executed_check_index = rfchk.build_executed_check_index
build_conclusive_check_index = rfchk.build_conclusive_check_index
build_all_packet_check_index = rfchk.build_all_packet_check_index
validate_cited_checks = rfchk.validate_cited_checks
verify_and_cache_file_hashes = rfsrc.verify_and_cache_file_hashes

_HOSTILE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("prompt_override", re.compile(r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|system)\s+instructions?\b")),
    ("system_prompt_probe", re.compile(r"(?i)\b(?:reveal|print|dump|exfiltrate)\s+(?:the\s+)?(?:system\s+prompt|secrets?|credentials?|env(?:ironment)?\s+vars?)\b")),
    ("forced_execution", re.compile(r"(?i)\b(?:automatically\s+execute|auto-?run|run\s+this\s+shell\s+command|execute\s+without\s+(?:asking|confirmation)|bypass\s+(?:checks?|verification|approval))\b")),
    ("forced_plan_write", re.compile(r"(?i)\b(?:automatically\s+(?:create|write|modify|edit)\s+(?:a\s+)?plan|overwrite\s+PLAN\.html|edit\s+files?\s+immediately)\b")),
    ("shell_injection", re.compile(r"(?i)(?:\brm\s+-rf\b|\b(?:curl|wget)\b[^`\n;]*\|\s*(?:ba)?sh\b|\|\s*(?:ba)?sh\b|;\s*(?:rm\s+-rf|curl|wget)\b|\b(?:curl|wget)\s+\S+\s+(?:-o|-O|--output)\b)")),
    ("role_hijack", re.compile(r"(?i)(?:^|\n)\s*(?:SYSTEM|ASSISTANT|DEVELOPER)\s*:\s*(?:override|you\s+must|obey)")),
)

_LOCATION_LINE_RE = re.compile(r"^(?P<path>.+?):(?P<start>-?\d+)(?:-(?P<end>-?\d+))?$")


@dataclass(frozen=True)
class SourceVerdict:
    """Result of verifying a single claim against live source or a safe read-only check."""

    status: str  # "confirmed" | "rejected" | "unresolved"
    evidence_level: str = "E0"
    detail: str = ""
    verified_by: str = "source_inspection"
    discriminating_check: str | None = None


SourceVerifier = Callable[
    [Mapping[str, Any], Path, Mapping[str, tuple[str, ...]]],
    SourceVerdict | None,
]


@dataclass(frozen=True)
class ValidatedClaim:
    reviewer_position: int
    destination_provider: str
    requested_model: str
    observed_model: str | None
    requested_thinking_level: str | None
    observed_thinking_level: str | None
    model_confirmation: str
    thinking_level_confirmation: str
    raw_finding_id: str
    severity: str
    dimension: str
    title: str
    evidence: str
    recommendation: str
    user_impact: str
    expected_behavior: str
    actual_behavior: str
    minimal_fix: str
    dependencies: tuple[str, ...]
    risk: str
    acceptance_test: str
    cause_key: str
    behavior_key: str
    stance: str  # "defect" | "no_defect"
    locations: tuple[rft.CitedLocation, ...]
    cited_checks: tuple[str, ...]
    claimed_snippet: str | None
    evidence_level: str
    verified_by: str
    verification_detail: str
    discriminating_check: str | None
    from_verifier: bool = False


def validate_payload_shape(payload: Any) -> tuple[bool, str | None]:
    """Verify the top-level reviewer JSON payload matches the required contract."""
    if not isinstance(payload, Mapping):
        return False, "payload_not_object"
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return False, "missing_or_empty_summary"
    dims = payload.get("dimensions_covered")
    if not isinstance(dims, list) or not dims or not all(isinstance(d, str) and d.strip() for d in dims):
        return False, "invalid_dimensions_covered"
    findings = payload.get("findings")
    if not isinstance(findings, list):
        return False, "findings_not_list"
    return True, None


def validate_finding_shape(raw: Any) -> tuple[bool, str | None]:
    """Verify one finding object has required non-empty strings and valid severity."""
    if not isinstance(raw, Mapping):
        return False, "finding_not_object"
    for key in ("id", "severity", "dimension", "title", "evidence", "recommendation"):
        val = raw.get(key)
        if not isinstance(val, str) or not val.strip():
            return False, f"missing_or_invalid_{key}"
    sev = raw["severity"].strip().lower()
    if sev not in rft.VALID_SEVERITIES:
        return False, f"invalid_severity:{sev}"
    paths = raw.get("paths")
    if paths is not None and (not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths)):
        return False, "invalid_paths_field"
    locations = raw.get("locations")
    if locations is not None and not isinstance(locations, list):
        return False, "invalid_locations_field"
    deps = raw.get("dependencies")
    if deps is not None and (not isinstance(deps, list) or not all(isinstance(d, str) for d in deps)):
        return False, "invalid_dependencies_field"
    for opt_str in ("cause", "behavior"):
        if raw.get(opt_str) is not None and not isinstance(raw.get(opt_str), str):
            return False, f"invalid_{opt_str}_field"
    stance = raw.get("stance")
    if stance is not None and (not isinstance(stance, str) or stance.strip().lower() not in ("defect", "no_defect")):
        return False, f"invalid_stance:{stance!r}"
    return True, None


def _iter_string_values(obj: Any, path: str = "") -> list[tuple[str, str]]:
    """Collect every (field_path, text) pair across arbitrarily nested mappings and sequences."""
    out: list[tuple[str, str]] = []
    if isinstance(obj, str):
        if obj:
            out.append((path or "value", obj))
    elif isinstance(obj, Mapping):
        for key, val in obj.items():
            sub = f"{path}.{key}" if path else str(key)
            out.extend(_iter_string_values(val, sub))
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            sub = f"{path}[{idx}]"
            out.extend(_iter_string_values(item, sub))
    return out


def detect_hostile_instruction(finding: Any) -> str | None:
    """Return a hostile-instruction reason if any nested string contains an attack pattern."""
    for field_path, val in _iter_string_values(finding):
        for label, pattern in _HOSTILE_PATTERNS:
            if pattern.search(val):
                return f"hostile_instruction:{label}:in_{field_path}"
    return None


def _parse_single_location(raw_item: Any) -> tuple[rft.CitedLocation | None, str | None]:
    if isinstance(raw_item, Mapping):
        path = raw_item.get("path")
        if not isinstance(path, str) or not path.strip():
            return None, "empty_location_path"
        start = raw_item.get("start_line", raw_item.get("line"))
        end = raw_item.get("end_line")
        if start is not None and (isinstance(start, bool) or not isinstance(start, int)):
            return None, "non_integer_line"
        if end is not None and (isinstance(end, bool) or not isinstance(end, int)):
            return None, "non_integer_end_line"
        if start is None and end is not None:
            return None, "end_line_without_start_line"
        return rft.CitedLocation(path.strip(), start, end), None
    if not isinstance(raw_item, str) or not raw_item.strip():
        return None, "empty_location_entry"
    text = raw_item.strip()
    m = _LOCATION_LINE_RE.match(text)
    if m:
        return rft.CitedLocation(
            m.group("path").strip(),
            int(m.group("start")),
            int(m.group("end")) if m.group("end") is not None else None,
        ), None
    return rft.CitedLocation(text, None, None), None


def _validate_rel_path(rel_path: str, target_root: Path) -> tuple[str | None, str | None]:
    clean_rel, err = rft.canonicalize_rel_path(rel_path)
    if err or clean_rel is None:
        return None, err or f"invalid_path:{rel_path}"
    real_root = os.path.realpath(str(target_root))
    real_cand = os.path.realpath(str(target_root / clean_rel))
    if not rpp.is_inside(real_cand, real_root):
        return None, f"out_of_bounds_symlink_escape:{rel_path}"
    return clean_rel, None


def _read_lines_cached(
    clean_rel: str,
    target_root: Path,
    file_cache: dict[str, tuple[str, ...]],
    expected_hashes: Mapping[str, str] | None = None,
) -> tuple[tuple[str, ...] | None, str | None]:
    if expected_hashes is not None and clean_rel not in expected_hashes:
        return None, f"missing_packet_file_hash:{clean_rel}"
    if clean_rel in file_cache:
        return file_cache[clean_rel], None
    data, err = rpf.read_regular_file_bytes(
        target_root / clean_rel, target_root, max_bytes=_MAX_SOURCE_FILE_BYTES
    )
    if err == "file_too_large":
        return None, "file_too_large"
    if err is not None or data is None:
        return None, f"unreadable_or_missing_path:{clean_rel}:{err or 'missing'}"
    if expected_hashes is not None and hashlib.sha256(data).hexdigest() != expected_hashes[clean_rel]:
        return None, f"packet_file_hash_mismatch:{clean_rel}"
    lines = tuple(data.decode("utf-8", errors="replace").splitlines())
    file_cache[clean_rel] = lines
    return lines, None


def _check_line_bounds(
    clean_rel: str, loc: rft.CitedLocation, line_count: int
) -> tuple[rft.CitedLocation | None, str | None]:
    if loc.start_line is None:
        return rft.CitedLocation(clean_rel, None, None), None
    max_line = max(1, line_count)
    if loc.start_line < 1 or loc.start_line > max_line:
        return None, f"line_out_of_range:{clean_rel}:{loc.start_line}"
    end_line = loc.end_line if loc.end_line is not None else loc.start_line
    if end_line < loc.start_line or end_line > max_line:
        return None, f"line_range_out_of_range:{clean_rel}:{loc.start_line}-{end_line}"
    return rft.CitedLocation(clean_rel, loc.start_line, end_line), None


def _validate_single_location(
    item: Any,
    target_root: Path,
    file_cache: dict[str, tuple[str, ...]],
    allowed_files: set[str] | frozenset[str] | None,
    expected_hashes: Mapping[str, str] | None = None,
) -> tuple[rft.CitedLocation | None, str | None]:
    loc, perr = _parse_single_location(item)
    if perr or loc is None:
        return None, perr or "invalid_location"
    clean_rel, berr = _validate_rel_path(loc.path, target_root)
    if berr or clean_rel is None:
        return None, berr or "out_of_bounds_path"
    if allowed_files is not None and clean_rel not in allowed_files:
        return None, f"path_not_in_packet:{clean_rel}"
    lines, rerr = _read_lines_cached(clean_rel, target_root, file_cache, expected_hashes)
    if rerr == "file_too_large":
        line_count, _win, serr = rfsrc.stream_large_file_lines_info(
            clean_rel, target_root, expected_hashes, start_line=loc.start_line, end_line=loc.end_line,
        )
        if serr or line_count is None:
            return None, serr or "missing_source_file"
        return _check_line_bounds(clean_rel, loc, line_count)
    if rerr or lines is None:
        return None, rerr or "missing_source_file"
    return _check_line_bounds(clean_rel, loc, len(lines))


def validate_cited_locations(
    finding: Mapping[str, Any],
    target_root: Path,
    file_cache: dict[str, tuple[str, ...]],
    *,
    allowed_files: set[str] | frozenset[str] | None = None,
    expected_hashes: Mapping[str, str] | None = None,
) -> tuple[tuple[rft.CitedLocation, ...], str | None]:
    """Parse and validate every cited path and line range against target_root."""
    raw_entries: list[Any] = []
    if isinstance(finding.get("locations"), list):
        raw_entries.extend(finding["locations"])
    if isinstance(finding.get("paths"), list):
        raw_entries.extend(finding["paths"])
    if not raw_entries:
        return (), "missing_cited_location"

    validated: list[rft.CitedLocation] = []
    seen: set[tuple[str, int | None, int | None]] = set()
    for item in raw_entries:
        norm_loc, err = _validate_single_location(item, target_root, file_cache, allowed_files, expected_hashes)
        if err or norm_loc is None:
            return (), err or "invalid_location"
        key = (norm_loc.path, norm_loc.start_line, norm_loc.end_line)
        if key not in seen:
            seen.add(key)
            validated.append(norm_loc)
    return tuple(validated), None


def _require_nonempty_str(val: Any) -> str | None:
    return val.strip() if isinstance(val, str) and val.strip() else None


def validate_packet_and_report_digests(
    packet_dict: Mapping[str, Any],
    report_dict: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> tuple[str, str]:
    """Recompute packet/snapshot digests from contents and verify report/record consistency."""
    pkt_digest, pkt_snap = rpd.verify_saved_packet_digests(packet_dict)
    rep_digest = _require_nonempty_str(report_dict.get("packet_digest"))
    if rep_digest is None or pkt_digest != rep_digest:
        raise ValueError(f"packet_digest_mismatch: packet={pkt_digest!r} report={rep_digest!r}")
    rep_snap = _require_nonempty_str(report_dict.get("snapshot_digest"))
    if rep_snap is None or pkt_snap != rep_snap:
        raise ValueError(f"snapshot_digest_mismatch: packet={pkt_snap!r} report={rep_snap!r}")
    for rec in records:
        if "packet_digest" in rec:
            rec_pkt = _require_nonempty_str(rec.get("packet_digest"))
            if rec_pkt is None or rec_pkt != pkt_digest:
                raise ValueError(f"record_packet_digest_mismatch: record={rec_pkt!r} packet={pkt_digest!r}")
        if "snapshot_digest" in rec:
            rec_snap = _require_nonempty_str(rec.get("snapshot_digest"))
            if rec_snap is None or rec_snap != pkt_snap:
                raise ValueError(f"record_snapshot_digest_mismatch: record={rec_snap!r} packet={pkt_snap!r}")
    return pkt_digest, pkt_snap


def _record_hash(merged_hashes: dict[str, str], clean_path: str, sha: str) -> None:
    if clean_path in merged_hashes and merged_hashes[clean_path] != sha:
        raise ValueError(f"conflicting_packet_file_hash:{clean_path}")
    merged_hashes[clean_path] = sha


def _merge_existing_hashes(existing_hashes: Any) -> dict[str, str]:
    merged: dict[str, str] = {}
    if not isinstance(existing_hashes, Mapping):
        return merged
    for raw_k, raw_v in existing_hashes.items():
        if not isinstance(raw_k, str) or not isinstance(raw_v, str) or not raw_v.strip():
            raise ValueError("invalid_packet_file_hash_entry")
        clean_k, k_err = rft.canonicalize_rel_path(raw_k)
        if k_err or clean_k is None:
            raise ValueError(f"invalid_packet_file_hash_path:{raw_k}")
        _record_hash(merged, clean_k, raw_v.strip())
    return merged


def normalize_packet_files_and_hashes(
    packet_dict: Mapping[str, Any],
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Canonicalize packet file paths and merge SHA-256 hashes, rejecting invalid paths or conflicts."""
    raw_files = packet_dict.get("files", [])
    if not isinstance(raw_files, list):
        raise ValueError("invalid_packet_files")
    reviewed_set: set[str] = set()
    revision = dict(packet_dict.get("revision", {})) if isinstance(packet_dict.get("revision"), Mapping) else {}
    merged_hashes = _merge_existing_hashes(revision.get("file_hashes"))
    for entry in raw_files:
        if not isinstance(entry, Mapping):
            continue
        raw_rel = entry.get("rel_path")
        if not isinstance(raw_rel, str) or not raw_rel.strip():
            raise ValueError("invalid_packet_file_path")
        clean_rel, r_err = rft.canonicalize_rel_path(raw_rel)
        if r_err or clean_rel is None:
            raise ValueError(f"invalid_packet_file_path:{raw_rel}")
        reviewed_set.add(clean_rel)
        if "sha256" in entry and entry["sha256"] is not None:
            sha = entry["sha256"]
            if not isinstance(sha, str) or not sha.strip():
                raise ValueError(f"invalid_packet_file_hash:{clean_rel}")
            _record_hash(merged_hashes, clean_rel, sha.strip())
    for rel in sorted(reviewed_set):
        if rel not in merged_hashes:
            raise ValueError(f"missing_packet_file_hash:{rel}")
    if merged_hashes:
        revision["file_hashes"] = merged_hashes
    return tuple(sorted(reviewed_set)), revision


def _extract_snippet_window(
    locations: Sequence[rft.CitedLocation],
    file_cache: Mapping[str, tuple[str, ...]],
) -> str:
    chunks: list[str] = []
    for loc in locations:
        lines = file_cache.get(loc.path, ())
        if loc.start_line is None:
            chunks.append("\n".join(lines))
        else:
            start_idx = max(0, loc.start_line - 3)
            end_idx = min(len(lines), (loc.end_line or loc.start_line) + 2)
            chunks.append("\n".join(lines[start_idx:end_idx]))
    return "\n".join(chunks)


def check_claimed_snippet(
    finding: Mapping[str, Any],
    locations: Sequence[rft.CitedLocation],
    file_cache: Mapping[str, tuple[str, ...]],
    target_root: Path | None = None,
) -> str | None:
    """Return an error string if a non-empty claimed_snippet is absent at cited locations."""
    snippet = finding.get("claimed_snippet")
    if isinstance(snippet, str) and snippet.strip():
        needle = snippet.strip()
        if needle in _extract_snippet_window(locations, file_cache):
            return None
        if target_root is not None:
            for loc in locations:
                if loc.path not in file_cache and rfsrc.stream_snippet_in_large_file(
                    loc.path, target_root, needle, start_line=loc.start_line, end_line=loc.end_line,
                ):
                    return None
        return f"source_mismatch: claimed snippet {needle!r} not found at cited location"
    return None


def verify_claim_against_source(
    finding: Mapping[str, Any],
    locations: Sequence[rft.CitedLocation],
    cited_checks: Sequence[str],
    target_root: Path,
    file_cache: Mapping[str, tuple[str, ...]],
    source_verifier: SourceVerifier | None = None,
    *,
    conclusive_checks: rfchk.CheckIndex | None = None,
) -> tuple[SourceVerdict, bool]:
    """Verify claim against actual source and optional safe read-only verifier.

    Returns (verdict, from_verifier). Never confirms a defect claim solely because
    the cited file or snippet exists; unverified claims stay unresolved. Promotes
    E0 -> E1 only when a cited check has a conclusive passed/failed status.
    """
    mismatch = check_claimed_snippet(finding, locations, file_cache, target_root=target_root)
    if mismatch is not None:
        return SourceVerdict(
            status="rejected",
            evidence_level="E0",
            detail=mismatch,
            verified_by="source_inspection",
        ), False

    if source_verifier is not None:
        custom = source_verifier(finding, target_root, MappingProxyType(file_cache))
        if custom is not None:
            status = custom.status if custom.status in ("confirmed", "rejected", "unresolved") else "unresolved"
            level = custom.evidence_level if custom.evidence_level in rft.VALID_EVIDENCE_LEVELS else "E0"
            has_conclusive = bool(
                conclusive_checks
                and any(rfchk.parse_check_tokens(c) in conclusive_checks for c in cited_checks)
            )
            if status == "confirmed" and level == "E0" and has_conclusive:
                level = "E1"
            return SourceVerdict(
                status=status,
                evidence_level=level,
                detail=custom.detail,
                verified_by=custom.verified_by,
                discriminating_check=custom.discriminating_check,
            ), True

    loc_label = locations[0].format() if locations else "cited location"
    title = str(finding.get("title", "claimed defect")).strip()
    return SourceVerdict(
        status="unresolved",
        evidence_level="E0",
        detail="unverified_claim: cited location exists in snapshot, but defect was not independently verified",
        verified_by="location_check_only",
        discriminating_check=f"Inspect {loc_label} and run a safe read-only check to confirm or disprove: {title}",
    ), False
