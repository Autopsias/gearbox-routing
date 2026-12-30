#!/usr/bin/env python3
"""eval_matching.py — defect matching, arm protocol, and parity helpers for eval_scoring.

Stdlib-only. Keeps location+claim verification, arm completeness checks,
thinking-level parity, and canonical comparison-limit helpers modular.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

_LOC_RE = re.compile(r"([A-Za-z0-9_./-]+):(\d+)(?:-(\d+))?")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MAX_LINE_SPAN = 5
_EXPECTED_REVIEWERS_BY_ARM: dict[str, int] = {
    "single_a": 1,
    "repeat_a": 2,
    "single_b": 1,
    "pair_ab": 2,
    "pair_ba": 2,
}
_CLAIM_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "check", "code", "file",
    "for", "from", "has", "in", "into", "is", "it", "line", "of", "on", "or",
    "that", "the", "this", "to", "uses", "with", "without",
})
_COMPARABLE_TOP_LIMIT_KEYS: tuple[str, ...] = ("timeout_seconds", "max_files")


def cost_completeness(known_reviewers: int, unknown_reviewers: int) -> str:
    if known_reviewers == 0 and unknown_reviewers == 0:
        return "no_completed_reviewers"
    if unknown_reviewers == 0:
        return "complete"
    if known_reviewers == 0:
        return "all_unknown"
    return "partial_unknown"


def _parse_location_dict(loc: Mapping[str, Any]) -> tuple[str, int, int] | None:
    path = str(loc.get("path", "")).strip()
    start = loc.get("start_line")
    if not path or not isinstance(start, int) or isinstance(start, bool):
        return None
    end_raw = loc.get("end_line")
    end = end_raw if isinstance(end_raw, int) and not isinstance(end_raw, bool) else start
    return (path, start, max(start, end))


def build_issue_locations(trial: Mapping[str, Any]) -> dict[str, list[tuple[str, int, int]]]:
    by_id: dict[str, list[tuple[str, int, int]]] = {}
    for issue in trial.get("verified_issues", []):
        if not isinstance(issue, Mapping):
            continue
        iid = str(issue.get("id", "")).strip()
        if not iid:
            continue
        locs = [p for raw in issue.get("locations", []) if isinstance(raw, Mapping) and (p := _parse_location_dict(raw))]
        if locs:
            by_id[iid] = locs
    return by_id


def _extract_item_locations(
    item: Mapping[str, Any],
    issue_locs: Mapping[str, Sequence[tuple[str, int, int]]],
) -> list[tuple[str, int, int]]:
    iid = str(item.get("issue_id", "")).strip()
    if iid and iid in issue_locs:
        return list(issue_locs[iid])
    direct = [p for raw in item.get("locations", []) if isinstance(raw, Mapping) and (p := _parse_location_dict(raw))]
    if direct:
        return direct
    allowed_files = {str(p).strip() for p in item.get("likely_files", []) if isinstance(p, str) and p.strip()}
    parsed: list[tuple[str, int, int]] = []
    for m in _LOC_RE.finditer(str(item.get("evidence", ""))):
        path, start = m.group(1), int(m.group(2))
        end = int(m.group(3)) if m.group(3) else start
        if not allowed_files or path in allowed_files:
            parsed.append((path, start, max(start, end)))
    return parsed


def _item_claim_tokens(
    item: Mapping[str, Any],
    paths_to_strip: Sequence[str],
    snippet_to_strip: str = "",
) -> set[str]:
    evidence = str(item.get("evidence", "")).lower()
    if snippet_to_strip:
        evidence = evidence.replace(snippet_to_strip.lower(), " ")
    parts = [
        str(item.get("title", "")).lower(),
        evidence,
        str(item.get("actual_behavior", "")).lower(),
        str(item.get("minimal_fix", "")).lower(),
    ]
    text = " ".join(parts)
    for path in paths_to_strip:
        if path:
            text = text.replace(path.lower(), " ")
    return set(_TOKEN_RE.findall(text))


def _claim_matches_expected(item_tokens: set[str], exp: Mapping[str, Any]) -> bool:
    groups = exp.get("claim_terms")
    if isinstance(groups, list) and groups:
        for group in groups:
            if not isinstance(group, list) or not group:
                return False
            group_tokens = {str(tok).strip().lower() for tok in group if str(tok).strip()}
            if not (item_tokens & group_tokens):
                return False
        return True
    exp_tokens = {tok for tok in _TOKEN_RE.findall(str(exp.get("title", "")).lower()) if tok not in _CLAIM_STOPWORDS}
    if not exp_tokens:
        return False
    return len(item_tokens & exp_tokens) >= min(2, len(exp_tokens))


def match_plan_item_to_expected(
    item: Mapping[str, Any],
    expected_list: Sequence[Mapping[str, Any]],
    issue_locs: Mapping[str, Sequence[tuple[str, int, int]]],
) -> str | None:
    """Match a verified PlanInputItem only when BOTH bound location AND claim substance agree."""
    locs = _extract_item_locations(item, issue_locs)
    if not locs:
        return None
    strip_paths = [lp for lp, _, _ in locs] + [
        str(p).strip() for p in item.get("likely_files", []) if isinstance(p, str) and p.strip()
    ]
    matched: list[tuple[Mapping[str, Any], set[str]]] = []
    for exp in expected_list:
        exp_path = str(exp["path"]).strip()
        exp_line = int(exp["line"])
        loc_ok = any(
            lp == exp_path and ls <= exp_line <= le and (le - ls) <= _MAX_LINE_SPAN
            for lp, ls, le in locs
        )
        if not loc_ok:
            continue
        tokens = _item_claim_tokens(item, strip_paths, str(exp.get("snippet") or "").strip())
        if _claim_matches_expected(tokens, exp):
            matched.append((exp, tokens))
    if not matched:
        return None
    best_exp, _ = max(matched, key=lambda pair: len(pair[1] & set(_TOKEN_RE.findall(str(pair[0]["title"]).lower()))))
    return str(best_exp["defect_id"])


def derive_reviewer_stats(trial: Mapping[str, Any]) -> dict[str, Any]:
    total_rows = completed = known = unknown = failed = refused = quota_refused = 0
    known_cost = 0.0
    identities: list[tuple[str, str]] = []
    for r in trial.get("reviewer_results", []):
        if not isinstance(r, Mapping):
            continue
        total_rows += 1
        status = str(r.get("status", "")).strip().lower()
        if status == "completed":
            completed += 1
            prov = str(r.get("provider", "")).strip().lower()
            model = str(r.get("observed_model") or r.get("model") or "").strip().lower()
            if prov or model:
                identities.append((prov, model))
            c = r.get("cost_usd")
            if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0:
                known += 1
                known_cost += float(c)
            else:
                unknown += 1
        elif status == "refused":
            refused += 1
        elif status == "quota_refused":
            quota_refused += 1
        elif status:
            failed += 1
    return {
        "total_rows": total_rows,
        "completed": completed,
        "known": known,
        "unknown": unknown,
        "failed": failed,
        "refused": refused,
        "quota_refused": quota_refused,
        "known_cost_usd": round(known_cost, 6),
        "identities": identities,
    }


def arm_protocol_ok(
    arm: str,
    trial_status: str,
    rstats: Mapping[str, Any],
    errors: int,
    skipped: int,
    is_capped: bool,
) -> bool:
    expected_n = _EXPECTED_REVIEWERS_BY_ARM.get(arm, int(rstats["total_rows"]))
    if expected_n <= 0 or is_capped or trial_status != "completed":
        return False
    if int(rstats["total_rows"]) != expected_n or int(rstats["completed"]) != expected_n:
        return False
    if int(rstats["failed"]) > 0 or int(rstats["refused"]) > 0 or int(rstats["quota_refused"]) > 0:
        return False
    if errors > 0 or skipped > 0:
        return False
    identities = list(rstats["identities"])
    if arm == "repeat_a" and len(identities) == 2 and identities[0] != identities[1]:
        return False
    if arm in ("pair_ab", "pair_ba") and len(identities) == 2 and identities[0] == identities[1]:
        return False
    return True


def reviewer_level_matches(r: Mapping[str, Any], expected_level: str) -> bool:
    if not expected_level:
        return False
    if str(r.get("thinking_level_confirmation", "")).strip().lower() != "confirmed":
        return False
    obs_level = str(r.get("observed_thinking_level") or "").strip().lower()
    req_level = str(r.get("requested_thinking_level") or "").strip().lower()
    return obs_level == expected_level and req_level == expected_level


def trial_thinking_level_state(trial: Mapping[str, Any], declared_level: str) -> tuple[str, bool]:
    trial_level = str(trial.get("shared_thinking_level") or declared_level).strip().lower()
    if not trial_level:
        return "", False
    if declared_level and trial_level != declared_level:
        return trial_level, False
    completed = [
        r
        for r in trial.get("reviewer_results", [])
        if isinstance(r, Mapping) and str(r.get("status", "")).strip().lower() == "completed"
    ]
    if not completed:
        return trial_level, False
    return trial_level, all(reviewer_level_matches(r, trial_level) for r in completed)


def canonical_trial_limits(trial: Mapping[str, Any], observations: Mapping[str, Any]) -> str:
    raw = trial.get("trial_limits")
    if not isinstance(raw, Mapping):
        raw = trial.get("limits")
    if isinstance(raw, Mapping):
        norm = {str(k): raw[k] for k in sorted(raw)}
    else:
        top = observations.get("limits", {})
        norm = (
            {k: top[k] for k in _COMPARABLE_TOP_LIMIT_KEYS if k in top}
            if isinstance(top, Mapping)
            else {}
        )
    return json.dumps(norm, sort_keys=True, separators=(",", ":"))
