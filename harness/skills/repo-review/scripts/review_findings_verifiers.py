#!/usr/bin/env python3
"""review_findings_verifiers.py — revision- and claim-bound JSON verification file loader.

Stdlib-only. Ensures verification verdicts loaded from a `--verifications` JSON
file bind strictly to packet_digest, snapshot_digest, reviewer identity, finding ID,
normalized locations, stance, and claim identity (issue_id or cause+behavior) so a
verdict can never transfer across revisions or unrelated reviewer claims.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, TypeGuard

import review_clients_envelope as rce
import review_findings_types as rft
import review_findings_validate as rfv

_LookupKey = tuple[str, str, int, str, str, tuple[rft.LocationTuple, ...], str]


@dataclass(frozen=True)
class _BoundVerdict:
    packet_digest: str
    snapshot_digest: str
    reviewer_position: int
    requested_model: str
    finding_id: str
    locations: tuple[rft.LocationTuple, ...]
    stance: str
    issue_id: str | None
    cause_key: str | None
    behavior_key: str | None
    claimed_snippet: str | None
    verdict: rfv.SourceVerdict


def load_json_object(path_str: str) -> dict[str, Any]:
    raw = Path(path_str).read_text(encoding="utf-8")
    parsed = rce.loads_strict_json(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {path_str}")
    return parsed


def build_verification_view(
    raw: Mapping[str, Any],
    pos: int,
    model_id: str,
    raw_id: str,
    locs: tuple[rft.CitedLocation, ...],
    *,
    packet_digest: str,
    snapshot_digest: str,
) -> dict[str, Any]:
    """Return a shallow copy of raw finding with coordinator-bound revision and claim metadata."""
    _cause, _behavior, cause_key, behavior_key, stance = rft.extract_claim_identity(raw)
    snippet = raw.get("claimed_snippet") if isinstance(raw.get("claimed_snippet"), str) else None
    view = dict(raw)
    view["_binding"] = {
        "packet_digest": packet_digest,
        "snapshot_digest": snapshot_digest,
        "reviewer_position": pos,
        "requested_model": model_id,
        "finding_id": raw_id.strip(),
        "locations": rft.canonical_location_tuples(locs),
        "cause_key": cause_key,
        "behavior_key": behavior_key,
        "stance": stance,
        "issue_id": rft.compute_stable_issue_id(locs, cause_key, behavior_key),
        "claimed_snippet": snippet,
    }
    return view


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"unbound_verification_entry: missing {label}")
    return value.strip()


def _resolve_entry_digest(entry: Mapping[str, Any], key: str, top_value: str | None) -> str:
    if key in entry and entry[key] is not None:
        val = _require_str(entry[key], key)
        if top_value is not None and val != top_value:
            raise ValueError(f"unbound_verification_entry: entry {key} conflicts with file {key}")
        return val
    if top_value is not None:
        return top_value
    raise ValueError(f"unbound_verification_entry: missing {key}")


def _normalize_bound_locations(raw_locs: Any) -> tuple[rft.LocationTuple, ...]:
    if not isinstance(raw_locs, list) or not raw_locs:
        raise ValueError("unbound_verification_entry: missing non-empty locations list")
    parsed: list[rft.CitedLocation] = []
    for item in raw_locs:
        loc, err = rfv._parse_single_location(item)
        if err or loc is None:
            raise ValueError(f"unbound_verification_entry: invalid location {item!r}: {err}")
        clean_path, perr = rft.canonicalize_rel_path(loc.path)
        if perr or clean_path is None:
            raise ValueError(f"unbound_verification_entry: invalid location {item!r}: {perr}")
        if loc.start_line is None:
            if loc.end_line is not None:
                raise ValueError(f"unbound_verification_entry: invalid location {item!r}: end_line_without_start_line")
            parsed.append(rft.CitedLocation(clean_path, None, None))
            continue
        end_line = loc.end_line if loc.end_line is not None else loc.start_line
        if loc.start_line < 1 or end_line < loc.start_line:
            raise ValueError(f"unbound_verification_entry: invalid location {item!r}: line_out_of_range")
        parsed.append(rft.CitedLocation(clean_path, loc.start_line, end_line))
    return rft.canonical_location_tuples(parsed)


def _parse_verdict_fields(entry: Mapping[str, Any]) -> rfv.SourceVerdict:
    raw_status = entry.get("status")
    if not isinstance(raw_status, str) or raw_status.strip() not in ("confirmed", "rejected", "unresolved"):
        raise ValueError(f"unbound_verification_entry: invalid status {raw_status!r}")
    status = raw_status.strip()

    raw_level = entry.get("evidence_level", "E0")
    if not isinstance(raw_level, str) or raw_level.strip() not in rft.VALID_EVIDENCE_LEVELS:
        raise ValueError(f"unbound_verification_entry: invalid evidence_level {raw_level!r}")
    ev_level = raw_level.strip()

    if "verified_by" in entry:
        raw_vb = entry["verified_by"]
        if not isinstance(raw_vb, str) or not raw_vb.strip():
            raise ValueError("unbound_verification_entry: invalid verified_by")
        verified_by = raw_vb.strip()
        if status == "confirmed" and verified_by.lower() in rft.UNVERIFIED_MARKERS:
            raise ValueError(f"unbound_verification_entry: unverified marker in verified_by {verified_by!r}")
    else:
        verified_by = "verification_file"

    detail = entry.get("detail", "")
    if not isinstance(detail, str):
        raise ValueError("unbound_verification_entry: detail must be a string")
    disc = entry.get("discriminating_check")
    if disc is not None and not isinstance(disc, str):
        raise ValueError("unbound_verification_entry: discriminating_check must be a string")
    return rfv.SourceVerdict(
        status=status,
        evidence_level=ev_level,
        detail=detail,
        verified_by=verified_by,
        discriminating_check=disc,
    )


def _parse_bound_entry(
    entry: Any,
    top_pkt: str | None,
    top_snap: str | None,
) -> _BoundVerdict:
    if not isinstance(entry, Mapping):
        raise ValueError("unbound_verification_entry: entry must be a JSON object")
    pkt_digest = _resolve_entry_digest(entry, "packet_digest", top_pkt)
    snap_digest = _resolve_entry_digest(entry, "snapshot_digest", top_snap)
    pos = entry.get("reviewer_position")
    if isinstance(pos, bool) or not isinstance(pos, int):
        raise ValueError("unbound_verification_entry: missing integer reviewer_position")
    model = _require_str(entry.get("requested_model"), "requested_model")
    fid = _require_str(entry.get("finding_id"), "finding_id")
    locs = _normalize_bound_locations(entry.get("locations"))
    stance_raw = entry.get("stance", "defect")
    if not isinstance(stance_raw, str) or stance_raw.strip().lower() not in ("defect", "no_defect"):
        raise ValueError("unbound_verification_entry: invalid stance")
    stance = stance_raw.strip().lower()

    raw_issue_id = entry.get("issue_id")
    if raw_issue_id is not None and not isinstance(raw_issue_id, str):
        raise ValueError("unbound_verification_entry: issue_id must be a string")
    issue_id = raw_issue_id.strip() if isinstance(raw_issue_id, str) and raw_issue_id.strip() else None
    raw_cause = entry.get("cause")
    raw_beh = entry.get("behavior")
    if raw_cause is not None and not isinstance(raw_cause, str):
        raise ValueError("unbound_verification_entry: cause must be a string")
    if raw_beh is not None and not isinstance(raw_beh, str):
        raise ValueError("unbound_verification_entry: behavior must be a string")
    cause_key = rft.normalize_token_key(raw_cause) if isinstance(raw_cause, str) and raw_cause.strip() else None
    behavior_key = rft.normalize_token_key(raw_beh) if isinstance(raw_beh, str) and raw_beh.strip() else None
    if issue_id is None and (cause_key is None or behavior_key is None):
        raise ValueError("unbound_verification_entry: requires issue_id or both cause and behavior")

    snippet = entry.get("claimed_snippet")
    if snippet is not None and not isinstance(snippet, str):
        raise ValueError("unbound_verification_entry: claimed_snippet must be a string")

    return _BoundVerdict(
        packet_digest=pkt_digest,
        snapshot_digest=snap_digest,
        reviewer_position=pos,
        requested_model=model,
        finding_id=fid,
        locations=locs,
        stance=stance,
        issue_id=issue_id,
        cause_key=cause_key,
        behavior_key=behavior_key,
        claimed_snippet=snippet,
        verdict=_parse_verdict_fields(entry),
    )


def _is_valid_loc_tuples(val: Any) -> TypeGuard[tuple[rft.LocationTuple, ...]]:
    if not isinstance(val, tuple) or not val:
        return False
    return all(
        isinstance(item, tuple)
        and len(item) == 3
        and isinstance(item[0], str)
        and bool(item[0])
        and isinstance(item[1], int) and not isinstance(item[1], bool)
        and isinstance(item[2], int) and not isinstance(item[2], bool)
        for item in val
    )


def _extract_binding_key(binding: Any) -> _LookupKey | None:
    if not isinstance(binding, Mapping):
        return None
    b_pkt = binding.get("packet_digest")
    b_snap = binding.get("snapshot_digest")
    b_pos = binding.get("reviewer_position")
    b_model = binding.get("requested_model")
    b_fid = binding.get("finding_id")
    b_locs = binding.get("locations")
    b_stance = binding.get("stance")
    if (
        not isinstance(b_pkt, str) or not b_pkt
        or not isinstance(b_snap, str) or not b_snap
        or isinstance(b_pos, bool) or not isinstance(b_pos, int)
        or not isinstance(b_model, str) or not b_model
        or not isinstance(b_fid, str) or not b_fid
        or not _is_valid_loc_tuples(b_locs)
        or not isinstance(b_stance, str) or not b_stance
    ):
        return None
    return (b_pkt, b_snap, b_pos, b_model, b_fid, b_locs, b_stance)


def _optional_top_digest(raw_map: Mapping[str, Any], key: str) -> str | None:
    if key not in raw_map or raw_map[key] is None:
        return None
    return _require_str(raw_map[key], key)


def _check_expected_digest(actual: str, expected: str | None, label: str) -> None:
    if expected is not None and actual != expected:
        raise ValueError(f"verification_digest_mismatch: {label}")


def _index_verdicts(
    raw_entries: list[Any],
    top_pkt: str | None,
    top_snap: str | None,
    expected_packet_digest: str | None,
    expected_snapshot_digest: str | None,
) -> dict[_LookupKey, list[_BoundVerdict]]:
    by_key: dict[_LookupKey, list[_BoundVerdict]] = {}
    seen_exact: set[tuple[_LookupKey, str | None, str | None, str | None, str | None]] = set()
    for raw_entry in raw_entries:
        bound = _parse_bound_entry(raw_entry, top_pkt, top_snap)
        _check_expected_digest(bound.packet_digest, expected_packet_digest, "packet_digest")
        _check_expected_digest(bound.snapshot_digest, expected_snapshot_digest, "snapshot_digest")
        key: _LookupKey = (
            bound.packet_digest, bound.snapshot_digest, bound.reviewer_position,
            bound.requested_model, bound.finding_id, bound.locations, bound.stance,
        )
        exact = (key, bound.issue_id, bound.cause_key, bound.behavior_key, bound.claimed_snippet)
        if exact in seen_exact:
            raise ValueError("duplicate_verification_entry")
        seen_exact.add(exact)
        by_key.setdefault(key, []).append(bound)
    return by_key


def _match_candidates(candidates: list[_BoundVerdict], binding: Mapping[str, Any]) -> rfv.SourceVerdict | None:
    matched = [
        cand.verdict
        for cand in candidates
        if (cand.issue_id is None or cand.issue_id == binding.get("issue_id"))
        and (cand.cause_key is None or cand.cause_key == binding.get("cause_key"))
        and (cand.behavior_key is None or cand.behavior_key == binding.get("behavior_key"))
        and (cand.claimed_snippet is None or cand.claimed_snippet == binding.get("claimed_snippet"))
    ]
    return matched[0] if len(matched) == 1 else None


def verifier_from_json(
    path_str: str,
    *,
    expected_packet_digest: str | None = None,
    expected_snapshot_digest: str | None = None,
) -> rfv.SourceVerifier:
    """Load a strictly revision- and claim-bound verification file into a SourceVerifier callback."""
    raw_map = load_json_object(path_str)
    if "verdicts" not in raw_map or not isinstance(raw_map["verdicts"], list):
        raise ValueError("unbound_verification_entry: expected JSON object with 'verdicts' list")
    top_pkt = _optional_top_digest(raw_map, "packet_digest")
    top_snap = _optional_top_digest(raw_map, "snapshot_digest")
    if top_pkt is not None:
        _check_expected_digest(top_pkt, expected_packet_digest, "packet_digest")
    if top_snap is not None:
        _check_expected_digest(top_snap, expected_snapshot_digest, "snapshot_digest")
    raw_entries = raw_map["verdicts"]
    if not raw_entries and (expected_packet_digest or expected_snapshot_digest) and (top_pkt is None or top_snap is None):
        raise ValueError("unbound_verification_entry: missing packet_digest or snapshot_digest")
    by_key = _index_verdicts(raw_entries, top_pkt, top_snap, expected_packet_digest, expected_snapshot_digest)

    def _verify(
        finding: Mapping[str, Any],
        _root: Path,
        _cache: Mapping[str, tuple[str, ...]],
    ) -> rfv.SourceVerdict | None:
        binding = finding.get("_binding")
        key = _extract_binding_key(binding)
        if key is None or not isinstance(binding, Mapping):
            return None
        return _match_candidates(by_key.get(key, []), binding)

    return _verify
