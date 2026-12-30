#!/usr/bin/env python3
"""Connect focused findings to verified local evidence and the next task (LEARN-02).

Standard-library only: minimized local store, citation verification, data-only route
advisories, unchanged improve_ledger writes, and per-client rollout activation.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import improve_ledger  # noqa: E402
from _improve_evidence_store import (  # noqa: E402
    DEFAULT_STORE_ROOT, NON_CORROBORATING_LINEAGES, RETENTION_DAYS, SCHEMA_VERSION,
    VALID_CLIENTS, VALID_ENVIRONMENTS, VALID_LINEAGES, VALID_REASON_CODES, VALID_ROLLOUT_STAGES,
    CitationResult, PrivateEvidenceStore, RolloutState, authorize_activation, build_evidence_ref,
    canonicalize_project, contains_untrusted_instructions, get_rollout_state, opaque_id,
    record_rollout_event, sha256_hex, sj, validate_evidence_ref, validate_identifier_slug,
    validate_store_root, verify_evidence_citation,
)

__all__ = [
    "DEFAULT_STORE_ROOT", "RETENTION_DAYS", "SCHEMA_VERSION", "VALID_CLIENTS", "VALID_ENVIRONMENTS",
    "VALID_LINEAGES", "VALID_REASON_CODES", "VALID_ROLLOUT_STAGES", "CitationResult", "EligibilityDecision",
    "EpisodeRecordResult", "EvidenceMatch", "PrivateEvidenceStore", "PromotionResult", "RetirementResult",
    "RolloutState", "authorize_activation", "build_evidence_ref", "canonicalize_project",
    "classify_task_eligibility", "contains_untrusted_instructions", "count_independent_sessions",
    "evaluate_fix_retirement", "get_rollout_state", "main", "match_known_cause", "promote_to_ledger",
    "record_episode", "record_rollout_event", "retrieve_route_evidence", "validate_store_root", "verify_evidence_citation",
]

SUBSTANTIVE_OUTCOMES = frozenset({"artifact_change", "checkable_answer", "verified_recovery", "terminal_halt"})
NON_VERIFICATION_RESPONSES = frozenset({"bulk_response", "silence", "accepted_proposal"})
_SELF_ORIGINS = frozenset({"improve", "improve_focus", "focused_check"})
SourceResolver = Callable[[dict[str, Any]], tuple[Path | None, Sequence[Path]]]


@dataclass(frozen=True)
class EligibilityDecision:
    status: str  # eligible | opt_out | excluded | inaccessible | unknown
    reason: str
    environment: str
    count_task: bool = False
    early_check: bool = False

@dataclass(frozen=True)
class EpisodeRecordResult:
    recorded: bool
    reason: str
    episode_key: str | None = None
    corroboration_eligible: bool = False
    independent_sessions: int = 0
    reopened: bool = False

@dataclass(frozen=True)
class EvidenceMatch:
    cause_key: str
    recommended_check: str
    observation_id: str
    independent_sessions: int
    citation_verified: bool
    advisory_only: bool = True
    invoked: bool = False
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

@dataclass(frozen=True)
class PromotionResult:
    promoted: bool
    reason: str
    distinct_sessions: int = 0

@dataclass(frozen=True)
class RetirementResult:
    retired: bool
    reason: str


def classify_task_eligibility(task: Mapping[str, Any]) -> EligibilityDecision:
    """Classify task eligibility BEFORE inspecting any finding or result payload."""
    env = str(task.get("environment") or "real").strip().lower()
    if env not in VALID_ENVIRONMENTS:
        return EligibilityDecision("unknown", "invalid_environment", "real")
    if task.get("opt_out") is True:
        return EligibilityDecision("opt_out", "opt_out", env)
    if task.get("inaccessible") is True:
        return EligibilityDecision("inaccessible", "inaccessible", env)
    if task.get("admin_chat") is True or str(task.get("task_kind") or "").strip().lower() == "administrative_chat":
        return EligibilityDecision("excluded", "administrative_chat", env)
    origin = str(task.get("origin") or "").strip().lower()
    if task.get("review_of_review") is True or task.get("is_focused_check") is True or task.get("improve_ran") is True or origin in _SELF_ORIGINS:
        return EligibilityDecision("excluded", "review_of_review", env)
    if task.get("agent_id") or task.get("is_child") is True or str(task.get("lineage") or "").strip().lower() == "child":
        return EligibilityDecision("excluded", "child_event", env)
    if task.get("dry_run") is True or task.get("synthetic") is True:
        return EligibilityDecision("excluded", "dry_run" if task.get("dry_run") is True else "synthetic", env)
    if task.get("early_correction") is True:
        return EligibilityDecision("eligible", "early_correction", env, count_task=False, early_check=True)
    outcome = str(task.get("outcome_kind") or "").strip().lower()
    if outcome in SUBSTANTIVE_OUTCOMES:
        return EligibilityDecision("eligible", outcome, env, count_task=True, early_check=False)
    return EligibilityDecision("unknown", "missing_or_unknown_outcome", env)


def _finite_ts(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(float(value)) else None

_MAX_RETIRED_TRACK = 64
_REF_SHA_RE = re.compile(r":sha256=([0-9a-f]{16})\b")


def _evidence_ref_hash(ref: Any) -> str | None:
    return (str(ref.get("excerpt_sha256") or "").strip() or None) if isinstance(ref, Mapping) else None

def _row_lineage_ids(row: Mapping[str, Any]) -> set[str]:
    return {v for k in ("originating_session", "parent_session_id", "root_session_id") if isinstance(row.get(k), str) and (v := str(row[k]).strip())}

def _quote_sha16(quote: str) -> str:
    return m.group(1) if (m := _REF_SHA_RE.search(quote)) else sha256_hex(quote)[:16]

def _format_ledger_citation(ref: Mapping[str, Any]) -> str:
    return f"ref:{ref['source_kind']}:{ref['source_id']}:L{ref['line_start']}-L{ref['line_end']}:sha256={str(ref['excerpt_sha256'])[:16]}"


def _independent_sessions_unlocked(
    state: Mapping[str, Any], *, environment: str, project_id: str, cause_key: str, min_recorded_at: float | None = None,
) -> list[dict[str, Any]]:
    """Return corroboration-eligible observations with distinct lineages and content hashes."""
    obs_map = state.get("observations")
    if not isinstance(obs_map, dict):
        return []
    cause_id = opaque_id(cause_key)
    if min_recorded_at is None:
        c_rec = (state.get("causes") or {}).get(f"{environment}:{project_id}:{cause_id}")
        min_recorded_at = float(c_rec.get("reopened_at", 0.0)) if (isinstance(c_rec, dict) and c_rec.get("status") == "reopened") else 0.0
    seen_lineage, seen_hashes, kept = set(), set(), []
    for row in sorted((r for r in obs_map.values() if isinstance(r, dict)), key=lambda r: float(r.get("recorded_at", 0.0))):
        if row.get("environment") != environment or row.get("project_id") != project_id or row.get("cause_key") != cause_id:
            continue
        if row.get("corroboration_eligible") is not True or float(row.get("recorded_at", 0.0)) < min_recorded_at:
            continue
        lineage_ids, ref_hash = _row_lineage_ids(row), _evidence_ref_hash(row.get("evidence_ref"))
        if not lineage_ids or ref_hash is None or (lineage_ids & seen_lineage) or ref_hash in seen_hashes:
            continue
        seen_lineage.update(lineage_ids)
        seen_hashes.add(ref_hash)
        kept.append(row)
    return kept

def count_independent_sessions(store: PrivateEvidenceStore, *, cause_key: str, canonical_project: str | Path, environment: str = "real", now: float | None = None) -> int:
    """Count distinct corroboration-eligible sessions for a project cause within retention."""
    return len(_independent_sessions_unlocked(store.read_snapshot(now=now), environment=environment, project_id=canonicalize_project(canonical_project), cause_key=cause_key))

def _episode_join_key(environment: str, client: str, project_id: str, session_id: str, task_id: str, action_id: str, revision: str, cause: str) -> str:
    return sha256_hex("\0".join((environment, client, project_id, session_id, task_id, action_id, revision, cause)))

def _is_corroboration_eligible(lineage: str, session_id: str, parent_session_id: str, root_session_id: str, corr_or_retired: set[str], all_lineage: set[str], ref_hash: str | None, corr_hashes: set[str]) -> bool:
    if lineage in NON_CORROBORATING_LINEAGES or ref_hash is None or ref_hash in corr_hashes:
        return False
    if (parent_session_id and (parent_session_id == session_id or parent_session_id in all_lineage)) or (root_session_id != session_id and root_session_id in all_lineage):
        return False
    return not ({x for x in (session_id, parent_session_id, root_session_id) if x} & corr_or_retired)


def _join_agreed(label: str, *values: Any, normalizer: Callable[[Any], str] = lambda v: str(v).strip()) -> str:
    found = [normalizer(v) for v in values if v is not None and str(v).strip()]
    if not found:
        raise ValueError(f"missing {label} in episode join identity")
    if len(set(found)) > 1:
        raise ValueError(f"conflicting {label} across episode join inputs")
    return found[0]


def _parse_episode_inputs(task: Mapping[str, Any], route_outcome: Mapping[str, Any], finding: Mapping[str, Any], *, environment: str) -> dict[str, Any]:
    env = _join_agreed("environment", environment, route_outcome.get("environment"), finding.get("environment"), normalizer=lambda v: str(v).strip().lower())
    client = _join_agreed("client", task.get("client"), route_outcome.get("client"), finding.get("client"), normalizer=lambda v: str(v).strip().lower())
    if client not in VALID_CLIENTS:
        raise ValueError(f"unsupported client: {client!r}")
    project_id = _join_agreed("canonical_project", task.get("canonical_project"), route_outcome.get("canonical_project"), finding.get("canonical_project"), normalizer=canonicalize_project)
    raw_session = _join_agreed("originating_session", task.get("originating_session"), route_outcome.get("originating_session"))
    raw_task = _join_agreed("task_id", task.get("task_id"), route_outcome.get("task_id"), finding.get("task_id"))
    raw_action = validate_identifier_slug(_join_agreed("action_id", task.get("action_id"), route_outcome.get("action_id"), finding.get("action_id")), "action_id")
    raw_rev = _join_agreed("revision", task.get("revision"), route_outcome.get("revision"), finding.get("revision"))
    raw_cause = validate_identifier_slug(str(finding.get("cause_key") or ""), "cause_key")
    reason_code, lineage = str(finding.get("reason_code") or "route_failure").strip(), str(task.get("lineage") or "original").strip().lower()
    if lineage not in VALID_LINEAGES or reason_code not in VALID_REASON_CODES:
        raise ValueError("invalid lineage or reason_code in episode join identity")
    session_id = opaque_id(raw_session)
    raw_parent = str(task.get("parent_session_id") or "").strip()
    parent_session, root_session = (opaque_id(raw_parent) if raw_parent else ""), opaque_id(str(task.get("root_session_id") or raw_parent or raw_session).strip())
    task_id, revision, action_id, cause_key = opaque_id(raw_task), opaque_id(raw_rev), opaque_id(raw_action), opaque_id(raw_cause)
    raw_rec = validate_identifier_slug(str(finding.get("recommended_check") or ""), "recommended_check", allow_empty=True)
    rec_check = opaque_id(raw_rec) if raw_rec else ""
    return {
        "environment": env, "client": client, "project_id": project_id, "session_id": session_id,
        "task_id": task_id, "action_id": action_id, "revision": revision, "cause_key": cause_key,
        "reason_code": reason_code, "recommended_check": rec_check, "lineage": lineage,
        "parent_session": parent_session, "root_session": root_session,
        "evidence_ref": validate_evidence_ref(finding.get("evidence_ref") or {}),
        "episode_key": _episode_join_key(env, client, project_id, session_id, task_id, action_id, revision, cause_key),
    }


def _apply_episode_insert(
    state: dict[str, Any], ep: Mapping[str, Any], elig: EligibilityDecision, ts: float, *, citation_verified: bool = False,
) -> tuple[EpisodeRecordResult, bool]:
    ep_key, project_id, cause_key = str(ep["episode_key"]), str(ep["project_id"]), str(ep["cause_key"])
    c_key = f"{elig.environment}:{project_id}:{cause_key}"
    c_rec: dict[str, Any] = dict(state["causes"].get(c_key) or {"status": "candidate", "reopen_count": 0, "last_recorded_at": 0.0})
    existing = state["observations"].get(ep_key)
    upgrading_derived = isinstance(existing, dict) and existing.get("lineage") in NON_CORROBORATING_LINEAGES and ep["lineage"] == "original"
    if existing is not None and not upgrading_derived:
        indep = len(_independent_sessions_unlocked(state, environment=elig.environment, project_id=project_id, cause_key=cause_key))
        return EpisodeRecordResult(False, "duplicate_episode", ep_key, False, indep), False
    if c_rec.get("status") == "verified_retired" and not citation_verified:
        return EpisodeRecordResult(False, "unverified_recurrence_held", ep_key, False, 0, False), False
    prior_all = [r for k, r in state["observations"].items() if not (upgrading_derived and k == ep_key) and isinstance(r, dict) and r.get("environment") == elig.environment and r.get("project_id") == project_id and r.get("cause_key") == cause_key]
    prior_corr = [r for r in prior_all if r.get("corroboration_eligible") is True]
    retired_sessions = {str(s) for s in (c_rec.get("retired_sessions") or ()) if isinstance(s, str)}
    if isinstance(c_rec.get("verified_by_session"), str) and c_rec["verified_by_session"]:
        retired_sessions.add(c_rec["verified_by_session"])
    corr_or_retired = retired_sessions | {s for r in prior_corr for s in _row_lineage_ids(r)}
    all_lineage = retired_sessions | {s for r in prior_all for s in _row_lineage_ids(r)}
    corr_hashes = {rh for r in prior_corr if (rh := _evidence_ref_hash(r.get("evidence_ref"))) is not None}
    corr_ok = _is_corroboration_eligible(str(ep["lineage"]), str(ep["session_id"]), str(ep["parent_session"]), str(ep["root_session"]), corr_or_retired, all_lineage, _evidence_ref_hash(ep["evidence_ref"]), corr_hashes)
    state["observations"][ep_key] = {
        "schema_version": SCHEMA_VERSION, "episode_key": ep_key, "environment": elig.environment, "client": ep["client"],
        "project_id": project_id, "originating_session": ep["session_id"], "parent_session_id": ep["parent_session"], "root_session_id": ep["root_session"],
        "task_id": ep["task_id"], "action_id": ep["action_id"], "revision": ep["revision"], "cause_key": cause_key,
        "reason_code": ep["reason_code"], "recommended_check": ep["recommended_check"], "lineage": ep["lineage"],
        "corroboration_eligible": corr_ok, "recorded_at": round(ts, 3), "evidence_ref": ep["evidence_ref"],
    }
    if not upgrading_derived:
        ctr = state["counters"][elig.environment]
        ctr["eligible_tasks"], ctr["early_corrections"] = ctr["eligible_tasks"] + int(elig.count_task), ctr["early_corrections"] + int(elig.early_check)
    reopened = False
    prior_hashes = {str(h) for h in (c_rec.get("retired_evidence_hashes") or ()) if isinstance(h, str)}
    if c_rec.get("status") == "verified_retired" and corr_ok and citation_verified and ts > float(c_rec.get("retired_at", 0.0)) and ep["evidence_ref"]["excerpt_sha256"] not in prior_hashes:
        c_rec["status"], c_rec["reopened_at"], c_rec["reopen_count"] = "reopened", round(ts, 3), int(c_rec.get("reopen_count", 0)) + 1
        reopened = True
    prev_last = _finite_ts(c_rec.get("last_recorded_at"))
    c_rec["last_recorded_at"] = round(max(prev_last, ts) if prev_last is not None else ts, 3)
    state["causes"][c_key] = c_rec
    indep = len(_independent_sessions_unlocked(state, environment=elig.environment, project_id=project_id, cause_key=cause_key))
    return EpisodeRecordResult(True, "reopened" if reopened else "recorded", ep_key, corr_ok, indep, reopened), True


def record_episode(
    store: PrivateEvidenceStore, *, task: Mapping[str, Any], route_outcome: Mapping[str, Any],
    finding: Mapping[str, Any] | None = None, now: float | None = None, source_resolver: SourceResolver | None = None,
) -> EpisodeRecordResult:
    """Join route outcome and focused finding into one minimized private local sighting."""
    elig = classify_task_eligibility(task)
    if elig.status == "opt_out":
        return EpisodeRecordResult(False, "opt_out")
    ts = time.time() if now is None else float(now)
    if elig.status in ("inaccessible", "unknown", "excluded"):
        return store.mutate(lambda st: (st["counters"][elig.environment].__setitem__(elig.status, st["counters"][elig.environment][elig.status] + 1) or EpisodeRecordResult(False, elig.reason), True), now=ts)
    if contains_untrusted_instructions(task.get("task_content")) or contains_untrusted_instructions(task.get("tool_output")):
        return EpisodeRecordResult(False, "untrusted_instruction_rejected")
    if task.get("clean") is True or finding is None or not str(finding.get("cause_key") or "").strip():
        def _count_clean(state: dict[str, Any]) -> tuple[EpisodeRecordResult, bool]:
            ctr = state["counters"][elig.environment]
            ctr["eligible_tasks"], ctr["early_corrections"], ctr["clean_results"] = ctr["eligible_tasks"] + int(elig.count_task), ctr["early_corrections"] + int(elig.early_check), ctr["clean_results"] + 1
            return EpisodeRecordResult(False, "clean_result"), True
        return store.mutate(_count_clean, now=ts)
    ep = _parse_episode_inputs(task, route_outcome, finding, environment=elig.environment)
    citation_ok = False
    if source_resolver is not None:
        src_path, roots = source_resolver(ep["evidence_ref"])
        citation_ok = verify_evidence_citation(ep["evidence_ref"], source_path=src_path, allowed_roots=roots).verified
    return store.mutate(lambda state: _apply_episode_insert(state, ep, elig, ts, citation_verified=citation_ok), now=ts)


def match_known_cause(
    store: PrivateEvidenceStore, *, client: str, canonical_project: str | Path, action_id: str, cause_key: str,
    allowed_checks: Collection[str], environment: str = "real", now: float | None = None,
    source_resolver: SourceResolver | None = None, task_content: str = "", tool_output: str = "",
) -> EvidenceMatch | None:
    """Match a known cause to one already-permitted check after verifying a local citation."""
    if client not in VALID_CLIENTS or environment not in VALID_ENVIRONMENTS or source_resolver is None:
        return None
    if contains_untrusted_instructions(task_content) or contains_untrusted_instructions(tool_output):
        return None
    project_id, snap = canonicalize_project(canonical_project), store.read_snapshot(now=now)
    cause_id, action_hash = opaque_id(cause_key), opaque_id(action_id)
    allowed_by_id = {opaque_id(c): c for c in allowed_checks if isinstance(c, str) and c.strip()}
    c_rec = (snap.get("causes") or {}).get(f"{environment}:{project_id}:{cause_id}")
    if isinstance(c_rec, dict) and c_rec.get("status") == "verified_retired":
        return None
    min_ts = float(c_rec.get("reopened_at", 0.0)) if (isinstance(c_rec, dict) and c_rec.get("status") == "reopened") else 0.0
    candidates = [r for r in (snap.get("observations") or {}).values() if isinstance(r, dict) and r.get("environment") == environment and r.get("project_id") == project_id and r.get("action_id") == action_hash and r.get("cause_key") == cause_id and r.get("recommended_check") in allowed_by_id and float(r.get("recorded_at", 0.0)) >= min_ts]
    candidates.sort(key=lambda r: float(r.get("recorded_at", 0.0)), reverse=True)
    chosen = next((c for c in candidates if verify_evidence_citation(c["evidence_ref"], source_path=(p := source_resolver(c["evidence_ref"]))[0], allowed_roots=p[1]).verified), None)
    if chosen is None:
        return None
    indep = len(_independent_sessions_unlocked(snap, environment=environment, project_id=project_id, cause_key=cause_id))
    return EvidenceMatch(cause_key, allowed_by_id[str(chosen["recommended_check"])], str(chosen["episode_key"]), indep, True, True, False)


def _resolve_bound_project(request: Any, context: Mapping[str, Any]) -> str | None:
    req_ws = getattr(request, "workspace", None)
    if not req_ws or not str(req_ws).strip():
        return None
    ws_project, ctx_project = canonicalize_project(req_ws), context.get("canonical_project")
    if ctx_project is None:
        return ws_project
    return ws_project if str(ctx_project).strip() and canonicalize_project(ctx_project) == ws_project else None


def retrieve_route_evidence(store: PrivateEvidenceStore, *, request: Any, selected_id: str | None, required_checks: Sequence[str], context: Mapping[str, Any]) -> dict[str, Any] | None:
    """Narrow data-only evidence lookup for skill_routes.resolve_route (never invokes checks)."""
    if not selected_id or not isinstance(context, Mapping):
        return None
    cause_key, bound_project = str(context.get("cause_key") or "").strip(), _resolve_bound_project(request, context)
    if not cause_key or not bound_project:
        return None
    allowed = set(required_checks)
    if isinstance(extra_allowed := context.get("allowed_checks"), (list, tuple, set, frozenset)):
        allowed.update(str(x) for x in extra_allowed if isinstance(x, str))
    match = match_known_cause(store, client=str(getattr(request, "client", "")), canonical_project=bound_project, action_id=str(getattr(request, "action_id", "")), cause_key=cause_key, allowed_checks=allowed, environment=str(context.get("environment") or "real"), now=context.get("now"), source_resolver=context.get("source_resolver"), task_content=str(context.get("task_content") or ""), tool_output=str(context.get("tool_output") or ""))
    return match.to_dict() if match is not None else None


def _has_materially_new_evidence(ledger_path: Path, cause_key: str, proposed_edit: str | None, verified_items: list[tuple[str, str, str]]) -> bool:
    if not ledger_path.is_file():
        return True
    parsed = sj.load_dict(ledger_path.read_bytes())
    rejections = [r for r in (sj.get_list(parsed, "rejections", []) or [] if parsed else []) if isinstance(r, dict)]
    if not rejections:
        return True
    cand_refs = {ref for _, ref, _ in verified_items} | {raw for _, _, raw in verified_items}
    cand_shas = {sha256_hex(raw)[:16] for _, _, raw in verified_items}
    cand_sessions = {s for s, _, _ in verified_items}
    matching = [r for r in rejections if (proposed_edit and r.get("edit") == proposed_edit) or r.get("cause_key") == cause_key or r.get("gap") == cause_key or bool(cand_refs & {str(q) for q in (r.get("evidence_then") or [])}) or bool(cand_shas & {_quote_sha16(str(q)) for q in (r.get("evidence_then") or [])}) or bool(cand_sessions & {str(s) for s in (r.get("sessions_then") or [])})]
    if not matching:
        return True
    prior_quotes = {str(q) for r in matching for q in (r.get("evidence_then") or [])}
    prior_shas = {_quote_sha16(q) for q in prior_quotes}
    prior_sessions = {str(s) for r in matching for s in (r.get("sessions_then") or [])}
    for gap in (sj.get_list(parsed, "gaps", []) or [] if parsed else []):
        if isinstance(gap, dict) and isinstance(gap.get("sightings"), list):
            prior_sessions.update(str(s["session"]) for s in gap["sightings"] if isinstance(s, dict) and (str(s.get("quote") or "") in prior_quotes or _quote_sha16(str(s.get("quote") or "")) in prior_shas) and s.get("session"))
    return any(ref not in prior_quotes and raw not in prior_quotes and sha256_hex(raw)[:16] not in prior_shas and sess not in prior_sessions for sess, ref, raw in verified_items)


def promote_to_ledger(
    store: PrivateEvidenceStore, *, ledger_path: Path, canonical_project: str | Path,
    cause_key: str, source_resolver: SourceResolver, approved_by: str, seen_date: str,
    is_new_rule: bool = True, repro_verified: bool = False, control_passed: bool = False,
    proposed_edit: str | None = None, environment: str = "real", now: float | None = None,
) -> PromotionResult:
    """Promote verified local sightings into the versioned ledger using minimized citation refs only."""
    if not isinstance(approved_by, str) or not approved_by.strip():
        return PromotionResult(False, "approval_required")
    if not repro_verified or not control_passed:
        return PromotionResult(False, "repro_and_control_required")
    project_id, cause_id = canonicalize_project(canonical_project), opaque_id(cause_key)
    snap = store.read_snapshot(now=now)
    c_rec = (snap.get("causes") or {}).get(f"{environment}:{project_id}:{cause_id}")
    if isinstance(c_rec, dict) and c_rec.get("status") == "verified_retired":
        return PromotionResult(False, "cause_verified_retired")
    rows = _independent_sessions_unlocked(snap, environment=environment, project_id=project_id, cause_key=cause_id)
    verified_items: list[tuple[str, str, str]] = []
    for row in rows:
        src_path, roots = source_resolver(row["evidence_ref"])
        ver = verify_evidence_citation(row["evidence_ref"], source_path=src_path, allowed_roots=roots)
        if ver.verified and ver.excerpt is not None:
            verified_items.append((str(row["originating_session"]), _format_ledger_citation(row["evidence_ref"]), ver.excerpt))
    if not verified_items:
        return PromotionResult(False, "missing_verified_citation")
    if is_new_rule and len(verified_items) < 2:
        return PromotionResult(False, "needs_two_independent_sessions", len(verified_items))
    if not _has_materially_new_evidence(ledger_path, cause_key, proposed_edit, verified_items):
        return PromotionResult(False, "rejected_without_materially_new_evidence", len(verified_items))
    distinct = 0
    for session_id, citation_ref, _ in verified_items:
        distinct = improve_ledger.add_sighting(ledger_path, cause_key, session_id, citation_ref, seen_date)
    return PromotionResult(True, "promoted", distinct)


def _validate_retirement_result(
    res: Mapping[str, Any], *, environment: str, project_id: str, cause_key: str, cause_rows: list[dict[str, Any]],
    last_recorded_at: float, ts: float,
) -> tuple[str | None, str]:
    if not (res.get("eligible") is True and res.get("clean") is True and res.get("verified") is True and res.get("after_fix") is True):
        return None, "later_result_not_verified"
    elig = classify_task_eligibility({"environment": res.get("environment", environment), **res})
    if elig.status != "eligible" or not elig.count_task or elig.environment != environment:
        return None, f"later_result_ineligible_{elig.reason}"
    if str(res.get("lineage") or "original").strip().lower() in NON_CORROBORATING_LINEAGES:
        return None, "later_result_non_corroborating_lineage"
    raw_proj, raw_action = res.get("canonical_project"), str(res.get("action_id") or "").strip()
    if not raw_proj or canonicalize_project(raw_proj) != project_id:
        return None, "later_result_project_mismatch"
    action_hash = opaque_id(raw_action) if raw_action else ""
    action_rows = [r for r in cause_rows if str(r.get("action_id") or "") == action_hash]
    if not action_rows:
        return None, "later_result_action_mismatch"
    if str(res.get("cause_key") or "").strip() != cause_key:
        return None, "later_result_cause_mismatch"
    recorded_checks = {str(r.get("recommended_check") or "") for r in action_rows if r.get("recommended_check")}
    res_check = str(res.get("checked_check") or res.get("recommended_check") or "").strip()
    if recorded_checks and (not res_check or opaque_id(res_check) not in recorded_checks):
        return None, "later_result_check_mismatch"
    raw_sess = str(res.get("session_id") or res.get("originating_session") or "").strip()
    if not raw_sess:
        return None, "later_result_same_session"
    later_sess = opaque_id(raw_sess)
    raw_parent = str(res.get("parent_session_id") or "").strip()
    later_parent, later_root = (opaque_id(raw_parent) if raw_parent else ""), opaque_id(str(res.get("root_session_id") or raw_parent or raw_sess).strip())
    prior_ids = {s for r in cause_rows for s in _row_lineage_ids(r)}
    if ({later_sess, later_parent, later_root} - {""}) & prior_ids:
        return None, "later_result_same_session"
    if (result_ts := _finite_ts(res.get("recorded_at"))) is None or not math.isfinite(ts):
        return None, "later_result_invalid_timestamp"
    if not (result_ts > last_recorded_at) or not (ts > last_recorded_at):
        return None, "later_result_not_after_failure"
    return later_sess, "ok"


def evaluate_fix_retirement(
    store: PrivateEvidenceStore, *, ledger_path: Path, canonical_project: str | Path, cause_key: str, layer: str,
    retired_date: str, built: str | None = None, response_kind: str = "verified_later_result",
    later_eligible_result: Mapping[str, Any] | None = None, approved_by: str | None = None, environment: str = "real", now: float | None = None,
) -> RetirementResult:
    """Atomically validate a later eligible result under lock and retire the fix."""
    if response_kind in NON_VERIFICATION_RESPONSES:
        return RetirementResult(False, f"invalid_verification_{response_kind}")
    if not isinstance(later_eligible_result, Mapping):
        return RetirementResult(False, "missing_later_eligible_result")
    later_res = later_eligible_result
    if not isinstance(approved_by, str) or not approved_by.strip():
        return RetirementResult(False, "approval_required")
    ts = time.time() if now is None else float(now)
    if not math.isfinite(ts):
        return RetirementResult(False, "later_result_invalid_timestamp")
    project_id, cause_id = canonicalize_project(canonical_project), opaque_id(cause_key)
    c_key = f"{environment}:{project_id}:{cause_id}"
    def _retire_atomic(state: dict[str, Any]) -> tuple[RetirementResult, bool]:
        c_rec = (state.get("causes") or {}).get(c_key) or {}
        cause_rows = [r for r in (state.get("observations") or {}).values() if isinstance(r, dict) and r.get("environment") == environment and r.get("project_id") == project_id and r.get("cause_key") == cause_id]
        if not cause_rows:
            return RetirementResult(False, "unknown_cause"), False
        obs_times = [t for r in cause_rows if (t := _finite_ts(r.get("recorded_at"))) is not None]
        if (last_rec := _finite_ts(c_rec.get("last_recorded_at"))) is not None:
            obs_times.append(last_rec)
        if not obs_times:
            return RetirementResult(False, "later_result_invalid_timestamp"), False
        later_session, err = _validate_retirement_result(later_res, environment=environment, project_id=project_id, cause_key=cause_key, cause_rows=cause_rows, last_recorded_at=max(obs_times), ts=ts)
        if later_session is None:
            return RetirementResult(False, err), False
        prior_hashes = {str((r.get("evidence_ref") or {}).get("excerpt_sha256") or "") for r in cause_rows if (r.get("evidence_ref") or {}).get("excerpt_sha256")}
        prior_sessions = {later_session} | {s for r in cause_rows for s in _row_lineage_ids(r)} | {opaque_id(v.strip()) for k in ("parent_session_id", "root_session_id") if isinstance(v := later_res.get(k), str) and v.strip()}
        improve_ledger.retire_gap(ledger_path, cause_key, layer, retired_date, built)
        rec: dict[str, Any] = {k: v for k, v in (c_rec or {"reopen_count": 0}).items() if k not in ("last_session", "last_revision")}
        rec.update(status="verified_retired", retired_at=round(ts, 3), verified_by_session=later_session, retired_evidence_hashes=sorted((set(rec.get("retired_evidence_hashes") or ()) | prior_hashes) - {""})[-_MAX_RETIRED_TRACK:], retired_sessions=sorted((set(rec.get("retired_sessions") or ()) | prior_sessions) - {""})[-_MAX_RETIRED_TRACK:])
        state["causes"][c_key] = rec
        return RetirementResult(True, "verified_retired"), True
    return store.mutate(_retire_atomic, now=ts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage LEARN-02 private evidence rollout state.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("rollout-status", "activate"):
        p = sub.add_parser(name)
        p.add_argument("--store", type=Path, default=DEFAULT_STORE_ROOT)
        p.add_argument("--client", choices=sorted(VALID_CLIENTS), required=True)
        p.add_argument("--policy-version", default="1.0.0")
        if name == "activate":
            p.add_argument("--operator", required=True)
    args = parser.parse_args(argv)
    store = PrivateEvidenceStore(args.store)
    out = get_rollout_state(store, args.client, policy_version=args.policy_version) if args.cmd == "rollout-status" else authorize_activation(store, args.client, responsible_operator=args.operator, policy_version=args.policy_version)
    print(json.dumps(out.to_dict(), indent=2, sort_keys=True))
    return 0

if __name__ == "__main__":
    sys.exit(main())
