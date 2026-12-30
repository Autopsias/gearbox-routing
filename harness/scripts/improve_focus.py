#!/usr/bin/env python3
"""Focused local evaluator for genuine task results (LEARN-01).

Standard-library only. Evaluates structured current-task evidence and optional
untrusted hook signals without calling any model, scanning transcripts,
creating schedules, asking questions, or consulting legacy `.finished` markers.
Deduplicates verified triggers atomically by `(originating_task, revision)`.
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import itertools
import json
import os
import re
import select
import sys
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from improve_focus_evidence import (  # noqa: E402
    MAX_COMMAND_SCAN,
    MAX_EVENTS,
    MAX_TEXT_LEN,
    REPEATED_FAILURE_THRESHOLD,
    REPEATED_REWORK_THRESHOLD,
    VERIFIED_COMPLETION_KINDS,
    VERIFIED_SUCCESS_STATUSES,
    find_explicit_correction,
    find_repeated_failure,
    find_repeated_rework,
    find_successful_recovery,
    is_dry_run_command,
    is_help_command,
    is_pushback,
    normalize_failure,
    verify_completion_evidence,
)

__all__ = [
    "AUTOMATED_ORIGINS", "FocusDecision", "MAX_COMMAND_SCAN", "MAX_EVENTS",
    "MAX_SIGNAL_BYTES", "MAX_SIGNAL_FILES", "MAX_SIGNAL_SCAN", "MAX_TEXT_LEN",
    "MIN_FOCUS_HOST_VERSION", "REPEATED_FAILURE_THRESHOLD", "REPEATED_REWORK_THRESHOLD",
    "SCHEMA_VERSION", "SUPPORTED_CAUSES", "VERIFIED_COMPLETION_KINDS", "VERIFIED_SUCCESS_STATUSES",
    "evaluate_task_result", "host_supports_focused_check", "is_dry_run_command",
    "is_help_command", "is_pushback", "main", "make_dedup_key",
    "normalize_failure", "read_untrusted_signals", "verify_completion_evidence",
]

SCHEMA_VERSION = 1
SUPPORTED_CAUSES = ("explicit_correction", "successful_recovery", "repeated_normalized_failure", "repeated_rework", "quiet_success")
_SELF_ORIGINS = frozenset({"improve", "improve_focus", "focused_check"})
AUTOMATED_ORIGINS = ("sdk", "codex_exec", "Claude Code")
MIN_FOCUS_HOST_VERSION: dict[str, tuple[int, int, int]] = {"claude": (2, 1, 0), "codex": (0, 2, 0)}
MAX_SIGNAL_FILES, MAX_SIGNAL_BYTES = 100, 8192
MAX_SIGNAL_SCAN = MAX_SIGNAL_FILES * 2
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


@dataclass(frozen=True)
class FocusDecision:
    should_check: bool
    cause: str | None
    reason: str
    task_id: str
    revision: str
    dedup_key: str | None = None
    genuine_completion: bool = False
    signal_seen: bool = False
    inline_checked: bool = False
    manual_review_preserved: bool = True
    evidence_summary: dict[str, Any] = field(default_factory=dict)
    rollout_stage: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_version(version: str) -> tuple[int, int, int] | None:
    if not isinstance(version, str) or not version.strip():
        return None
    m = _SEMVER_RE.search(version.strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


def host_supports_focused_check(client: str, client_version: str = "", host_supports_focus: bool | None = None) -> bool:
    if host_supports_focus is not None:
        return bool(host_supports_focus)
    if not client_version:
        return True
    parsed = _parse_version(client_version)
    return parsed is not None and parsed >= MIN_FOCUS_HOST_VERSION.get(client.lower(), (0, 0, 0))


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _project_scope(evidence: Mapping[str, Any]) -> str:
    raw = evidence.get("canonical_project") or evidence.get("workspace") or evidence.get("project_id") or evidence.get("project")
    if not raw or not str(raw).strip():
        return ""
    s = str(raw).strip()
    if re.fullmatch(r"[0-9a-f]{64}", s):
        return s
    if s.lower().startswith("project:"):
        return _sha256_hex(f"project:{s[8:].strip().lower()}")
    return _sha256_hex(f"path:{Path(s).expanduser().resolve()}")


def make_dedup_key(task_id: str, revision: str, project_scope: str = "") -> str:
    return _sha256_hex(f"{project_scope}\0{task_id}\0{revision}") if project_scope else _sha256_hex(f"{task_id}\0{revision}")


def _codex_improve_enabled(env: Mapping[str, str]) -> bool:
    home_dir = Path(env["HOME"]) if env.get("HOME") else Path.home()
    codex_home = Path(env.get("CODEX_HOME") or (home_dir / ".codex"))
    skill = codex_home / "skills" / "improve-harness" / "SKILL.md"
    if not skill.is_file():
        skill = home_dir / ".agents" / "skills" / "improve-harness" / "SKILL.md"
    if not skill.is_file():
        return False
    config = codex_home / "config.toml"
    if not config.is_file():
        return True
    try:
        with config.open("rb") as stream:
            entries = tomllib.load(stream).get("skills", {}).get("config", [])
    except (OSError, ValueError):
        return False
    return not any(
        isinstance(e, dict) and e.get("enabled") is False
        and (e.get("name") == "improve-harness" or Path(str(e.get("path", ""))).expanduser() == skill)
        for e in entries
    )


def _is_opted_out(state_dir: Path, evidence: Mapping[str, Any], env: Mapping[str, str], client: str) -> bool:
    if evidence.get("opt_out") is True or env.get("IMPROVE_NUDGE") == "off" or (state_dir / "DISABLED").exists():
        return True
    return client.lower() == "codex" and not _codex_improve_enabled(env)


def _signal_matches(sig: dict[str, Any], session_hash: str, task_id: str, revision: str) -> bool:
    sig_task = sig.get("task_id") if isinstance(sig.get("task_id"), str) else ""
    sig_task_hash = sig.get("task_hash") if isinstance(sig.get("task_hash"), str) else ""
    sig_rev = sig.get("revision") if isinstance(sig.get("revision"), str) else ""
    sig_rev_hash = sig.get("revision_hash") if isinstance(sig.get("revision_hash"), str) else ""
    sig_sh = sig.get("session_hash") if isinstance(sig.get("session_hash"), str) else ""
    if task_id and (sig_task_hash or sig_task):
        task_ok = (sig_task_hash == _sha256_hex(task_id)) if sig_task_hash else (sig_task == task_id)
        if not task_ok:
            return False
        if not revision:
            return True
        if sig_rev_hash:
            return sig_rev_hash == _sha256_hex(revision)
        return not sig_rev or sig_rev == revision
    return bool(session_hash and sig_sh == session_hash)


def _read_signal_file(path: Path, base: Path, session_hash: str, task_id: str, revision: str) -> dict[str, Any] | None:
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(base) or resolved.parent != base:
            return None
        st = resolved.stat(follow_symlinks=False)
        if not (0 < st.st_size <= MAX_SIGNAL_BYTES):
            return None
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    sig = dict(raw)
    sig["trusted"] = False
    return sig if _signal_matches(sig, session_hash, task_id, revision) else None


def _read_indexed_signals(state_dir: Path, session_hash: str, task_id: str, revision: str) -> list[dict[str, Any]]:
    idx_dir = state_dir / "signal_index"
    if not idx_dir.is_dir():
        return []
    base = idx_dir.resolve()
    names: list[str] = []
    if task_id and revision:
        names.append(f"t-{make_dedup_key(task_id, revision)}.json")
    if task_id:
        names.append(f"k-{_sha256_hex(task_id)}.json")
    if session_hash:
        names.append(f"s-{session_hash}.json")
    matched: list[dict[str, Any]] = []
    seen_raw: set[str] = set()
    for name in names:
        sig = _read_signal_file(idx_dir / name, base, session_hash, task_id, revision)
        if sig is not None:
            fp = json.dumps(sig, sort_keys=True, separators=(",", ":"))
            if fp not in seen_raw:
                seen_raw.add(fp)
                matched.append(sig)
    return matched


def read_untrusted_signals(state_dir: Path, *, session_id: str = "", task_id: str = "", revision: str = "") -> list[dict[str, Any]]:
    """Read bounded untrusted hook signals (O(1) index first, bounded newest-first fallback). Never reads `.finished`."""
    session_hash = _sha256_hex(session_id) if session_id else ""
    if indexed := _read_indexed_signals(state_dir, session_hash, task_id, revision):
        return indexed
    sig_dir = state_dir / "signals"
    if not sig_dir.is_dir():
        return []
    base, sh_prefix = sig_dir.resolve(), session_hash[:16]
    heap: list[tuple[int, float, int, Path]] = []
    try:
        with os.scandir(sig_dir) as it:
            for seq, entry in enumerate(itertools.islice(it, MAX_SIGNAL_SCAN)):
                if not entry.name.endswith(".json") or entry.name.startswith("."):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if 0 < st.st_size <= MAX_SIGNAL_BYTES:
                    item = (1 if (sh_prefix and sh_prefix in entry.name) else 0, st.st_mtime, seq, Path(entry.path))
                    if len(heap) < MAX_SIGNAL_FILES:
                        heapq.heappush(heap, item)
                    elif item > heap[0]:
                        heapq.heapreplace(heap, item)
    except OSError:
        return []
    matched: list[dict[str, Any]] = []
    for _, _, _, path in sorted(heap, reverse=True):
        if (sig := _read_signal_file(path, base, session_hash, task_id, revision)) is not None:
            matched.append(sig)
    return matched


def _claim_dedup(state_dir: Path, task_id: str, revision: str, cause: str, now: float, project_scope: str = "") -> tuple[bool, str]:
    """Atomically claim `(project_scope, task_id, revision)` once using O_CREAT | O_EXCL."""
    key = make_dedup_key(task_id, revision, project_scope)
    eval_dir = state_dir / "evaluated"
    eval_dir.mkdir(parents=True, exist_ok=True)
    base = eval_dir.resolve()
    target = (eval_dir / f"{key}.json").resolve()
    if not target.is_relative_to(base) or target.parent != base:
        raise ValueError("dedup target escaped state_dir")
    payload = json.dumps({
        "schema_version": SCHEMA_VERSION, "dedup_key": key, "project_scope": project_scope,
        "task_hash": _sha256_hex(task_id), "revision_hash": _sha256_hex(revision),
        "cause": cause, "evaluated_at": round(now, 3),
    })
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o600)  # single-writer: O_CREAT|O_EXCL atomic create-once dedup claim; path-contained: target resolved inside eval_dir
    except FileExistsError:
        return False, key
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    return True, key


def _select_cause(evidence: Mapping[str, Any], completion_ok: bool, completion_reason: str) -> tuple[str | None, str, dict[str, Any]]:
    if corr := find_explicit_correction(evidence):
        return "explicit_correction", "matched", corr
    if rec := find_successful_recovery(evidence):
        return "successful_recovery", "matched", rec
    if fail := find_repeated_failure(evidence):
        return "repeated_normalized_failure", "matched", fail
    if rw := find_repeated_rework(evidence):
        return "repeated_rework", "matched", rw
    if completion_ok:
        return "quiet_success", "matched", {"completion": "verified"}
    return None, completion_reason, {}


def _is_self_triggered(evidence: Mapping[str, Any]) -> bool:
    if evidence.get("improve_ran") is True or evidence.get("is_focused_check") is True:
        return True
    origin = str(evidence.get("origin") or "").strip().lower()
    source = str(evidence.get("source") or "").strip().lower()
    return origin in _SELF_ORIGINS or source in _SELF_ORIGINS


def _apply_rollout_stage(
    evidence_store: Any, client: str, *, manual_start: bool, ts: float, policy_version: str = "1.0.0",
) -> str | None:
    if evidence_store is None:
        return None
    import improve_evidence as ie

    if client.strip().lower() not in ie.VALID_CLIENTS:
        return "observation_only"
    store = evidence_store if isinstance(evidence_store, ie.PrivateEvidenceStore) else ie.PrivateEvidenceStore(Path(evidence_store))
    if manual_start:
        ie.record_rollout_event(store, client, event_kind="manual_start", policy_version=policy_version, now=ts)
    state = ie.record_rollout_event(store, client, event_kind="eligible_close", policy_version=policy_version, now=ts)
    return state.stage


def evaluate_task_result(
    evidence: Mapping[str, Any], *, state_dir: Path, now: float | None = None,
    env: Mapping[str, str] | None = None, evidence_store: Any = None,
) -> FocusDecision:
    """Evaluate current-task evidence and optional untrusted signals once per task+revision."""
    active_env, ts = (os.environ if env is None else env), (time.time() if now is None else float(now))
    client = str(evidence.get("client") or "claude")
    task_id, revision = str(evidence.get("task_id") or "").strip(), str(evidence.get("revision") or "").strip()
    if _is_opted_out(state_dir, evidence, active_env, client):
        return FocusDecision(False, None, "opt_out", task_id, revision)
    if evidence.get("agent_id"):
        return FocusDecision(False, None, "child_agent", task_id, revision)
    if evidence.get("automated") is True or str(evidence.get("origin") or "").startswith(AUTOMATED_ORIGINS):
        return FocusDecision(False, None, "automated_session", task_id, revision)
    if _is_self_triggered(evidence):
        return FocusDecision(False, None, "self_triggered", task_id, revision)
    if evidence.get("synthetic") is True:
        return FocusDecision(False, None, "synthetic", task_id, revision)
    if not host_supports_focused_check(client, str(evidence.get("client_version") or ""), evidence.get("host_supports_focus")):
        return FocusDecision(False, None, "older_host_manual_review", task_id, revision)

    signal_seen = bool(read_untrusted_signals(
        state_dir, session_id=str(evidence.get("session_id") or "").strip(), task_id=task_id, revision=revision,
    ))
    completion_ok, completion_reason = verify_completion_evidence(
        evidence.get("completion"), command=evidence.get("command"), task=evidence,
    )
    cause, reason, summary = _select_cause(evidence, completion_ok, completion_reason)
    if cause is None:
        return FocusDecision(False, None, reason, task_id, revision, signal_seen=signal_seen, inline_checked=not signal_seen)
    if not task_id or not revision:
        return FocusDecision(False, None, "missing_task_identity", task_id, revision, genuine_completion=completion_ok, signal_seen=signal_seen, inline_checked=not signal_seen)
    claimed, dedup_key = _claim_dedup(state_dir, task_id, revision, cause, ts, _project_scope(evidence))
    if not claimed:
        return FocusDecision(False, None, "duplicate", task_id, revision, dedup_key=dedup_key, genuine_completion=completion_ok, signal_seen=signal_seen, inline_checked=not signal_seen)
    stage = _apply_rollout_stage(
        evidence_store, client, manual_start=evidence.get("manual_start") is True,
        ts=ts, policy_version=str(evidence.get("policy_version") or "1.0.0"),
    )
    if stage == "observation_only":
        return FocusDecision(
            False, cause, "observation_only", task_id, revision, dedup_key=dedup_key,
            genuine_completion=completion_ok, signal_seen=signal_seen, inline_checked=not signal_seen,
            evidence_summary=summary, rollout_stage="observation_only",
        )
    return FocusDecision(
        True, cause, "matched", task_id, revision, dedup_key=dedup_key,
        genuine_completion=completion_ok, signal_seen=signal_seen, inline_checked=not signal_seen,
        evidence_summary=summary, rollout_stage=stage,
    )


REFUSED_INPUT = frozenset({"invalid_input", "unverified_intent", "no_evidence", "missing_task_identity"})
EXAMPLE = ('{"client": "claude", "session_id": "<id>", "task_id": "<short task name>", "revision": "<commit or PR>", '
           '"workspace": "<repo path>", "completion": {"kind": "merge", "verified": true}}')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate current-task evidence once per task and revision.")
    parser.add_argument("--state-dir", default=None, help="State directory (defaults to IMPROVE_NUDGE_STATE_DIR or ~/.gearbox-state/improve)")
    parser.add_argument("--evidence-store", default=None, help="Optional private evidence store directory for per-client rollout stage")
    parser.add_argument("--input", default="-", help="JSON evidence file path or '-' for stdin")
    args = parser.parse_args(argv)
    sd = Path(args.state_dir or os.environ.get("IMPROVE_NUDGE_STATE_DIR") or (Path.home() / ".gearbox-state" / "improve"))
    env_ev = os.environ.get("IMPROVE_EVIDENCE_STORE")
    if args.evidence_store:
        ev_store: Path | None = Path(args.evidence_store)
    elif env_ev:
        ev_store = Path(env_ev)
    elif args.state_dir is None and not os.environ.get("IMPROVE_NUDGE_STATE_DIR"):
        ev_store = sd / "evidence-store"
    else:
        ev_store = None
    try:
        if args.input == "-" and not select.select([sys.stdin], [], [], 5)[0]:
            raise ValueError("no input")  # an open, silent stdin would block forever
        data = json.loads(sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    live_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if live_id and isinstance(data, dict) and data.get("client") == "claude":
        data["session_id"] = live_id  # agents have sent another session's id
    decision = evaluate_task_result(data, state_dir=sd, evidence_store=ev_store) if isinstance(data, dict) else FocusDecision(False, None, "invalid_input", "", "")
    print(json.dumps(decision.to_dict()))
    if decision.reason in REFUSED_INPUT:  # stderr: callers parse stdout
        print("improve-focus: nothing was counted. Send this JSON on stdin once, with your own values: " + EXAMPLE, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
