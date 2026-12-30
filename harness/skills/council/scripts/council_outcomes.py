#!/usr/bin/env python3
"""Local outcome counting and privacy-preserving reporting for /council (S04).

Standard-library only. Counts real comparisons, confirmed targeted replies, isolated
builds, changed decisions (requiring structured host verification), confirmations, and
unknowns. Counts each case once, excludes synthetic examples from real use, reports
denominators, calls, errors, skips, capped runs, and unresolved disputes (debates +
latest host decision), and never exports raw conversations.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from evidence import (  # noqa: E402, F401
    VALID_EVIDENCE_KINDS, VALID_OUTCOMES, check_host_evidence, is_strict_int,
    parse_host_evidence_json, validate_host_evidence,
)
from protocol import ProviderProtocolError, parse_strict_json_object  # noqa: E402
from providers import CouncilError, CouncilInputError, PrivacyGateError  # noqa: E402
from room import (  # noqa: E402
    RoomError, _room_dir_for, _utc_now, default_state_root,
    load_or_create_room_locked, resolve_private_state_root, state_lock,
    validate_room_id, write_room_json_atomic,
)

SYNTHETIC_ROOM_PREFIXES: tuple[str, ...] = ("probe-", "synthetic-", "example-", "demo-")
_INTERNAL_STATE_ENTRIES: frozenset[str] = frozenset({
    "budgets", "auto_events.ndjson", "auto_events.ndjson.lock",
    "auto_triggers.json", "auto_triggers.json.lock",
})
_SAFE_LABEL_RE = re.compile(r"^[a-z0-9_-]{1,40}$")


def record_case_outcome(
    room_id: str, repo_root: Path, *, decision: str, outcome: str,
    host_evidence: dict[str, Any] | None = None, analysis: str = "",
    evidence_turn_seqs: list[int] | None = None, unresolved_disputes: list[str] | None = None,
    synthetic: bool = False, state_root: Path | None = None,
) -> dict[str, Any]:
    """Record a separate host decision with outcome classification and structured host evidence."""
    if not isinstance(decision, str) or not decision.strip():
        raise CouncilInputError("decision must be a non-empty string")
    if not isinstance(analysis, str):
        raise CouncilInputError("analysis must be a string")
    if not isinstance(synthetic, bool):
        raise CouncilInputError("synthetic must be a strict boolean")
    if unresolved_disputes is not None and (not isinstance(unresolved_disputes, list) or any(not isinstance(u, str) for u in unresolved_disputes)):
        raise CouncilInputError("unresolved_disputes must be a list of strings")
    norm_outcome = outcome.strip().lower() if isinstance(outcome, str) else ""
    if norm_outcome not in VALID_OUTCOMES:
        raise CouncilInputError(f"invalid outcome {outcome!r}; expected one of: {', '.join(sorted(VALID_OUTCOMES))}")

    clean_id = validate_room_id(room_id)
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")

    with state_lock(room_dir):
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
        clean_evidence = validate_host_evidence(norm_outcome, host_evidence, repo_root=real_repo, candidates=state.get("candidates", []))
        valid_seqs = {int(t["seq"]) for t in state["turns"]}
        seqs = list(evidence_turn_seqs or [])
        bad_seqs = [s for s in seqs if not is_strict_int(s) or s not in valid_seqs]
        if bad_seqs:
            raise CouncilInputError(f"unknown evidence_turn_seqs: {bad_seqs!r}")
        entry: dict[str, Any] = {
            "seq": len(state["host_decisions"]) + 1, "timestamp": _utc_now(),
            "decision": decision.strip(), "analysis": analysis.strip(), "evidence_turn_seqs": seqs,
            "unresolved_disputes": [u.strip() for u in (unresolved_disputes or []) if u.strip()],
            "outcome": norm_outcome, "host_evidence": clean_evidence, "synthetic": synthetic,
        }
        if synthetic:
            state["synthetic"] = True
        state["host_decisions"].append(entry)
        write_room_json_atomic(room_dir, state)
    return copy.deepcopy(entry)


def is_synthetic_room(room_id: str, state: dict[str, Any]) -> tuple[bool, str | None]:
    """Return (True, reason) when a room is a synthetic example, probe, or demo."""
    if state.get("synthetic") is True:
        return True, "marked_synthetic"
    decisions = state.get("host_decisions")
    if isinstance(decisions, list) and any(
        isinstance(d, dict) and d.get("synthetic") is True for d in decisions
    ):
        return True, "marked_synthetic"
    lowered = room_id.strip().lower()
    if any(lowered.startswith(prefix) for prefix in SYNTHETIC_ROOM_PREFIXES):
        return True, "synthetic_prefix"
    return False, None


def _is_internal_state_entry(name: str) -> bool:
    return name in _INTERNAL_STATE_ENTRIES or (name.startswith(".auto_triggers.json.") and name.endswith(".tmp"))


def _read_private_file_bytes(
    path: Path, label: str, *, perm_reason: str, check_owner: bool = False,
) -> tuple[bytes | None, str | None]:
    """Read a private regular file via O_NOFOLLOW without mutating or creating lock files."""
    if path.is_symlink():
        return None, f"symlink_{label}"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, f"missing_{label}"
    except OSError:
        return None, f"unreadable_{label}"
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, f"non_regular_{label}"
        if check_owner and hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None, f"unowned_{label}"
        if (st.st_mode & 0o077) != 0:
            return None, perm_reason
        fh = os.fdopen(fd, "rb")
    finally:
        if fh is None:
            os.close(fd)
    with fh:
        return fh.read(), None


def _read_room_readonly(room_dir: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read room.json fail-closed without mutating or creating lock files."""
    raw, err = _read_private_file_bytes(room_dir / "room.json", "room_json", perm_reason="unsafe_room_permissions")
    if raw is None:
        return None, err
    try:
        return parse_strict_json_object(raw.decode("utf-8"), context="room.json"), None
    except (UnicodeDecodeError, ProviderProtocolError):
        return None, "corrupt_room_json"


def _classify_case_outcome(state: dict[str, Any]) -> tuple[str, bool, bool]:
    """Return (outcome, has_host_evidence, unverified_change_demoted) from the latest valid host decision."""
    decisions = state.get("host_decisions")
    if not isinstance(decisions, list) or not decisions:
        return "unknown", False, False
    latest = decisions[-1]
    if not isinstance(latest, dict):
        return "unknown", False, False
    raw_out = latest.get("outcome")
    norm = raw_out.strip().lower() if isinstance(raw_out, str) else ""
    raw_dec = latest.get("decision")
    if not isinstance(raw_dec, str) or not raw_dec.strip():
        return "unknown", False, norm == "changed"
    if norm not in VALID_OUTCOMES:
        return "unknown", False, False
    raw_cands = state.get("candidates")
    cands: list[Any] = raw_cands if isinstance(raw_cands, list) else []
    ev = latest.get("host_evidence")
    has_ev = False if ev is None else check_host_evidence(ev, candidates=cands)[0]
    if norm == "changed":
        if not has_ev:
            return "unknown", False, True
        return "changed", True, False
    return norm, has_ev, False


def _count_turns(turns: list[Any]) -> dict[str, Any]:
    ask_guests: set[str] = set()
    ask_ok_guests: set[str] = set()
    calls = {"ask": 0, "follow": 0, "debate": 0, "build": 0}
    turn_errors = unknown_interrupted = targeted_attempts = targeted_confirmed = 0
    for t in turns:
        if not isinstance(t, dict):
            continue
        kind, status, speaker = str(t.get("kind", "")), str(t.get("status", "")), str(t.get("speaker", ""))
        ok_verified = status == "ok" and t.get("model_verified") is True
        if kind in ("ask", "follow", "debate"):
            calls[kind] += 1
        if kind == "ask" and speaker:
            ask_guests.add(speaker)
            if ok_verified:
                ask_ok_guests.add(speaker)
        if kind in ("follow", "debate"):
            targeted_attempts += 1
            if ok_verified:
                targeted_confirmed += 1
        if status == "error":
            turn_errors += 1
        elif status == "unknown":
            unknown_interrupted += 1
    return {
        "comparison_attempted": len(ask_guests) >= 2, "comparison_completed": len(ask_ok_guests) >= 2,
        "targeted_attempts": targeted_attempts, "targeted_confirmed": targeted_confirmed,
        "calls": calls, "turn_errors": turn_errors, "unknown_interrupted": unknown_interrupted,
    }


def _count_candidates(candidates: list[Any]) -> tuple[int, int, int, int]:
    build_attempts = staged_builds = verified_builds = build_errors = 0
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        build_attempts += 1
        c_status = str(cand.get("status", ""))
        if c_status == "staged_verified":
            staged_builds += 1
            verified_builds += 1
        elif c_status == "staged_unverified":
            staged_builds += 1
        elif c_status in ("error", "rejected"):
            build_errors += 1
    return build_attempts, staged_builds, verified_builds, build_errors


def _count_unresolved_disputes(debates: list[Any], host_decisions: list[Any]) -> int:
    """Count unresolved disputes across debates plus the latest host decision snapshot."""
    debate_count = 0
    for d in debates:
        if isinstance(d, dict) and isinstance(d.get("unresolved_disputes"), list):
            debate_count += sum(
                1 for item in d["unresolved_disputes"]
                if (isinstance(item, dict) and bool(item)) or (isinstance(item, str) and bool(item.strip()))
            )
    host_count = 0
    if host_decisions and isinstance(host_decisions[-1], dict):
        latest_ud = host_decisions[-1].get("unresolved_disputes")
        if isinstance(latest_ud, list):
            host_count = sum(1 for item in latest_ud if isinstance(item, str) and bool(item.strip()))
    return debate_count + host_count


def _summarize_room_metrics(room_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Extract privacy-safe structural counts for one real room (no prompts/answers)."""
    raw_turns, raw_debates = state.get("turns"), state.get("debates")
    raw_cands, raw_decisions = state.get("candidates"), state.get("host_decisions")
    turns: list[Any] = raw_turns if isinstance(raw_turns, list) else []
    debates: list[Any] = raw_debates if isinstance(raw_debates, list) else []
    candidates: list[Any] = raw_cands if isinstance(raw_cands, list) else []
    host_decisions: list[Any] = raw_decisions if isinstance(raw_decisions, list) else []

    t_stats = _count_turns(turns)
    build_attempts, staged_builds, verified_builds, build_errors = _count_candidates(candidates)
    t_stats["calls"]["build"] = build_attempts
    capped_runs = sum(1 for d in debates if isinstance(d, dict) and d.get("stop_reason") == "round_cap")
    unresolved_disputes = _count_unresolved_disputes(debates, host_decisions)
    outcome, has_evidence, demoted = _classify_case_outcome(state)

    return {
        "case_hash": hashlib.sha256(room_id.encode("utf-8")).hexdigest()[:12],
        **t_stats,
        "build_attempts": build_attempts, "staged_builds": staged_builds,
        "verified_builds": verified_builds, "build_errors": build_errors,
        "capped_runs": capped_runs, "unresolved_disputes": unresolved_disputes,
        "outcome": outcome, "has_host_evidence": has_evidence,
        "unverified_change_demoted": demoted,
    }


def _empty_report(state_root: Path) -> dict[str, Any]:
    return {
        "mode": "report", "status": "ok", "providers_called": 0,
        "conversations_exported": False, "state_root_exists": state_root.exists(), "empty": True,
        "denominators": {
            "total_rooms_scanned": 0, "excluded_synthetic_cases": 0, "real_cases": 0,
            "known_outcomes": 0, "comparison_attempts": 0, "targeted_reply_attempts": 0, "build_attempts": 0,
        },
        "counts": {
            "real_comparisons": 0, "confirmed_targeted_replies": 0, "cases_with_confirmed_targeted_reply": 0,
            "isolated_builds": 0, "verified_isolated_builds": 0, "cases_with_isolated_build": 0,
            "decisions_with_host_evidence": 0,
        },
        "outcomes": {"changed": 0, "confirmed": 0, "unknown": 0},
        "calls": {"ask": 0, "follow": 0, "debate": 0, "build": 0, "total": 0},
        "errors": {"turn_errors": 0, "unknown_interrupted": 0, "build_errors": 0, "unverified_change_demoted": 0, "total": 0},
        "skips": {"total": 0, "by_reason": {}}, "capped_runs": 0, "unresolved_disputes": 0,
        "automated_one_shots": {
            "completed_consultations": 0, "failed_consultations": 0, "skipped_consultations": 0,
            "provider_calls": 0, "by_caller": {}, "skip_reasons": {},
        },
    }


def _safe_label(val: Any, default: str) -> str:
    if isinstance(val, str) and _SAFE_LABEL_RE.fullmatch(norm := val.strip().lower()):
        return norm
    return default


def _is_synthetic_auto_event(event: dict[str, Any]) -> bool:
    if event.get("synthetic") is True:
        return True
    return any(
        isinstance(event.get(k), str) and str(event[k]).strip().lower().startswith(SYNTHETIC_ROOM_PREFIXES)
        for k in ("budget_token", "budget_id", "budget_id_hash", "token")
    )


def _record_auto_event(report: dict[str, Any], event: dict[str, Any]) -> None:
    if _is_synthetic_auto_event(event):
        return
    auto, caller = report["automated_one_shots"], _safe_label(event.get("caller"), "unknown")
    raw_calls = event.get("providers_called")
    calls = raw_calls if (is_strict_int(raw_calls) and raw_calls >= 0) else 0
    status = str(event.get("status", "")).strip().lower()
    c_entry = auto["by_caller"].setdefault(caller, {"completed": 0, "failed": 0, "skipped": 0, "provider_calls": 0})
    if status == "skipped":
        auto["skipped_consultations"] += 1
        c_entry["skipped"] += 1
        reason = _safe_label(event.get("skip_reason"), "other")
        auto["skip_reasons"][reason] = int(auto["skip_reasons"].get(reason, 0)) + 1
        return
    auto["provider_calls"] += calls
    c_entry["provider_calls"] += calls
    bucket = "completed" if (status in ("ok", "partial") and calls > 0) else "failed"
    auto[f"{bucket}_consultations"] += 1
    c_entry[bucket] += 1


def _accumulate_auto_events(report: dict[str, Any], state_root: Path) -> None:
    raw, err = _read_private_file_bytes(
        state_root / "auto_events.ndjson", "auto_events", perm_reason="unsafe_auto_events_permissions", check_owner=True,
    )
    if raw is None:
        if err and err != "missing_auto_events":
            _bump_skip(report, err)
        return
    for raw_line in raw.split(b"\n"):
        if not raw_line.strip():
            continue
        try:
            _record_auto_event(report, parse_strict_json_object(raw_line.decode("utf-8"), context="auto_events.ndjson"))
        except (UnicodeDecodeError, ProviderProtocolError):
            _bump_skip(report, "corrupt_auto_event")


def _bump_skip(report: dict[str, Any], reason: str) -> None:
    report["skips"]["total"] += 1
    by_reason = report["skips"]["by_reason"]
    by_reason[reason] = int(by_reason.get(reason, 0)) + 1


def _accumulate_case(report: dict[str, Any], case: dict[str, Any]) -> None:
    denom, counts = report["denominators"], report["counts"]
    denom["real_cases"] += 1
    denom["comparison_attempts"] += int(bool(case["comparison_attempted"]))
    counts["real_comparisons"] += int(bool(case["comparison_completed"]))
    denom["targeted_reply_attempts"] += case["targeted_attempts"]
    counts["confirmed_targeted_replies"] += case["targeted_confirmed"]
    counts["cases_with_confirmed_targeted_reply"] += int(case["targeted_confirmed"] > 0)
    denom["build_attempts"] += case["build_attempts"]
    counts["isolated_builds"] += case["staged_builds"]
    counts["verified_isolated_builds"] += case["verified_builds"]
    counts["cases_with_isolated_build"] += int(case["staged_builds"] > 0)

    outcome = case["outcome"]
    report["outcomes"][outcome] += 1
    if outcome in ("changed", "confirmed"):
        denom["known_outcomes"] += 1
    if outcome == "changed" and case["has_host_evidence"]:
        counts["decisions_with_host_evidence"] += 1

    for k in ("ask", "follow", "debate", "build"):
        report["calls"][k] += case["calls"][k]
        report["calls"]["total"] += case["calls"][k]

    errs = report["errors"]
    errs["turn_errors"] += case["turn_errors"]
    errs["unknown_interrupted"] += case["unknown_interrupted"]
    errs["build_errors"] += case["build_errors"]
    errs["unverified_change_demoted"] += int(bool(case["unverified_change_demoted"]))
    errs["total"] = errs["turn_errors"] + errs["unknown_interrupted"] + errs["build_errors"]
    report["capped_runs"] += case["capped_runs"]
    report["unresolved_disputes"] += case["unresolved_disputes"]


def _scan_room_entry(report: dict[str, Any], entry: Path, seen_rooms: set[str]) -> None:
    if _is_internal_state_entry(entry.name):
        return
    if entry.is_symlink():
        _bump_skip(report, "symlink_skipped")
        return
    if not entry.is_dir():
        _bump_skip(report, "non_room_entry")
        return
    report["denominators"]["total_rooms_scanned"] += 1
    state, err_reason = _read_room_readonly(entry)
    if state is None:
        _bump_skip(report, err_reason or "unreadable_room_json")
        return
    room_id = str(state.get("room_id") or entry.name)
    if room_id in seen_rooms:
        _bump_skip(report, "duplicate_room_id")
        return
    seen_rooms.add(room_id)
    is_synth, synth_reason = is_synthetic_room(room_id, state)
    if is_synth:
        report["denominators"]["excluded_synthetic_cases"] += 1
        _bump_skip(report, synth_reason or "marked_synthetic")
        return
    _accumulate_case(report, _summarize_room_metrics(room_id, state))


def build_outcome_report(state_root: Path | None = None) -> dict[str, Any]:
    """Aggregate local /council rooms into privacy-preserving outcome counts (0 model calls)."""
    target = default_state_root() if state_root is None else state_root
    if not isinstance(target, Path):
        raise CouncilInputError("state_root must be a Path")
    if target.is_symlink():
        raise PrivacyGateError(f"refusing symlinked state_root: {target}")
    report = _empty_report(target)
    if not target.exists():
        return report
    st = os.lstat(target)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PrivacyGateError(f"state_root is not a regular directory: {target}")
    if (st.st_mode & 0o077) != 0:
        raise PrivacyGateError(f"state_root {target} has unsafe mode {stat.S_IMODE(st.st_mode):o}; expected 0700")
    seen_rooms: set[str] = set()
    for entry in sorted(target.iterdir(), key=lambda p: p.name):
        _scan_room_entry(report, entry, seen_rooms)
    _accumulate_auto_events(report, target)
    report["empty"] = (
        report["denominators"]["real_cases"] == 0
        and report["automated_one_shots"]["completed_consultations"] == 0
    )
    return report


def format_report_markdown(report: dict[str, Any]) -> str:
    """Render a redacted Markdown summary of the local outcome report."""
    d, c, o = report["denominators"], report["counts"], report["outcomes"]
    calls, errs, skips, auto = report["calls"], report["errors"], report["skips"], report["automated_one_shots"]
    return "\n".join([
        "# Council Local Outcome Report", "",
        "- Conversations exported: `false` (counts only; no prompts, replies, or diffs).",
        f"- Real cases (denominator): `{d['real_cases']}` (rooms scanned: `{d['total_rooms_scanned']}`, synthetic excluded: `{d['excluded_synthetic_cases']}`).",
        "", "| Metric | Value | Denominator |", "| --- | ---: | ---: |",
        f"| Real comparisons | {c['real_comparisons']} | {d['comparison_attempts']} attempted / {d['real_cases']} cases |",
        f"| Confirmed targeted replies | {c['confirmed_targeted_replies']} | {d['targeted_reply_attempts']} calls ({c['cases_with_confirmed_targeted_reply']}/{d['real_cases']} cases) |",
        f"| Isolated builds (staged / verified) | {c['isolated_builds']} / {c['verified_isolated_builds']} | {d['build_attempts']} attempts ({c['cases_with_isolated_build']}/{d['real_cases']} cases) |",
        f"| Changed decisions (host-verified) | {o['changed']} ({c['decisions_with_host_evidence']} evidenced) | {d['known_outcomes']} known / {d['real_cases']} cases |",
        f"| Confirmed decisions | {o['confirmed']} | {d['known_outcomes']} known / {d['real_cases']} cases |",
        f"| Unknown outcomes | {o['unknown']} | {d['real_cases']} cases |",
        f"| Provider calls (ask / follow / debate / build) | {calls['total']} ({calls['ask']}/{calls['follow']}/{calls['debate']}/{calls['build']}) | — |",
        f"| Errors (turn / unknown / build) | {errs['total']} ({errs['turn_errors']}/{errs['unknown_interrupted']}/{errs['build_errors']}) | — |",
        f"| Skips | {skips['total']} | {json.dumps(skips['by_reason'], sort_keys=True)} |",
        f"| Capped debate runs / unresolved disputes | {report['capped_runs']} / {report['unresolved_disputes']} | — |",
        "", "## Automated One-Shot Consultations", "", "| Metric | Value |", "| --- | ---: |",
        f"| Completed consultations | {auto['completed_consultations']} |",
        f"| Failed consultations | {auto['failed_consultations']} |",
        f"| Skipped consultations | {auto['skipped_consultations']} |",
        f"| Provider calls | {auto['provider_calls']} |",
        f"| By caller | {json.dumps(auto['by_caller'], sort_keys=True)} |",
        f"| Skip reasons | {json.dumps(auto['skip_reasons'], sort_keys=True)} |", "",
    ])


def run_report_cli(argv: list[str]) -> int:
    """CLI entrypoint for `council.py report`."""
    ap = argparse.ArgumentParser(prog="council.py report", description="Report local /council outcome counts without exporting conversations.")
    ap.add_argument("--state-root", default=None, help="Private state root outside the repository")
    ap.add_argument("--markdown", action="store_true", help="Print a redacted Markdown table instead of JSON")
    ap.add_argument("--out-file", default=None, help="Write report output to this file")
    args = ap.parse_args(argv)
    try:
        report = build_outcome_report(Path(args.state_root) if args.state_root else None)
    except CouncilError as exc:
        print(json.dumps({"status": "refused", "error_type": type(exc).__name__, "error": str(exc)}, indent=2), file=sys.stderr)
        return 2
    rendered = format_report_markdown(report) if args.markdown else (json.dumps(report, indent=2) + "\n")
    if args.out_file:
        try:
            Path(args.out_file).write_text(rendered, encoding="utf-8")  # single-writer: caller-specified report output
        except OSError as exc:
            print(json.dumps({"status": "refused", "error_type": "OSError", "error": f"could not write --out-file: {exc}"}), file=sys.stderr)
            return 2
    else:
        sys.stdout.write(rendered)
    return 0
