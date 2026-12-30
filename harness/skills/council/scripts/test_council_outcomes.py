#!/usr/bin/env python3
"""End-to-end and negative/bypass matrix tests for local outcome reporting (S04)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import council  # noqa: E402
import providers  # noqa: E402
import room  # noqa: E402
from council_outcomes import (  # noqa: E402
    _read_room_readonly,
    build_outcome_report,
    format_report_markdown,
    record_case_outcome,
)
from policy_auto import AUTO_EVENTS_FILENAME, dispatch_authorized_one_shot  # noqa: E402
from providers import CouncilInputError, PrivacyGateError  # noqa: E402
from room import canonical_guest_ws, record_host_decision, sha256_text, write_room_json_atomic  # noqa: E402
from test_callers import _read_calls, _write_instrumented_guest  # noqa: E402

VALID_CMD_EVIDENCE: dict[str, Any] = {
    "kind": "command",
    "argv": ["pytest", "tests/test_sqlite_lock.py"],
    "exit_code": 0,
    "observed": "PRIVATE_EVIDENCE_CANARY: 20 passed under 4 workers",
}


def _make_private_state_root(base: Path) -> Path:
    root = base / "state_rooms"
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    return root


def _make_turn(
    seq: int, *, kind: str, speaker: str, room_dir: Path, session_id: str, model: str,
    status: str = "ok", answer: str | None = "verified reply", prompt: str = "SENSITIVE_PROMPT_CANARY",
    error_kind: str | None = None, error: str | None = None,
) -> dict[str, Any]:
    ws = canonical_guest_ws(room_dir, speaker)
    ws.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(ws, 0o700)
    return {
        "seq": seq, "kind": kind, "round": 1 if kind == "debate" else 0,
        "timestamp": "2026-12-18T18:00:00Z", "call_id": f"call-{seq:04d}",
        "prompt_sha256": sha256_text(prompt), "prompt": prompt, "speaker": speaker, "status": status,
        "requested_model": model, "actual_model": model if status == "ok" else None,
        "model_verified": status == "ok", "session_id": session_id if status == "ok" else None,
        "guest_dir": str(ws), "answer": answer if status == "ok" else None,
        "answer_sha256": sha256_text(answer) if (status == "ok" and answer is not None) else None,
        "error_kind": error_kind, "error": error, "elapsed_s": 0.1,
        "reconciled": True, "relayed_objections": [],
    }


def _write_room(
    state_root: Path, room_id: str, repo_root: Path, *,
    turns_spec: list[dict[str, Any]], debates: list[dict[str, Any]] | None = None,
    candidates: list[dict[str, Any]] | None = None, host_decisions: list[dict[str, Any]] | None = None,
    synthetic: bool = False,
) -> Path:
    room_dir = state_root / room_id
    room_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(room_dir, 0o700)
    turns: list[dict[str, Any]] = []
    guests: dict[str, dict[str, Any]] = {}
    for idx, spec in enumerate(turns_spec, start=1):
        turn = _make_turn(idx, room_dir=room_dir, **spec)
        turns.append(turn)
        spk = turn["speaker"]
        if spk not in guests:
            ok = turn["status"] == "ok"
            guests[spk] = {
                "guest": spk, "session_id": turn["session_id"] if ok else None,
                "guest_dir": turn["guest_dir"], "requested_model": turn["requested_model"],
                "actual_model": turn["actual_model"] if ok else None, "status": "ready" if ok else "failed",
            }
    state: dict[str, Any] = {
        "schema_version": 1, "room_id": room_id, "project_root": str(Path(os.path.realpath(str(repo_root)))),
        "created_at": "2026-12-18T18:00:00Z", "updated_at": "2026-12-18T18:00:00Z",
        "next_seq": len(turns) + 1, "guests": guests, "turns": turns, "pending_calls": {},
        "host_decisions": list(host_decisions or []), "debates": list(debates or []),
        "candidates": list(candidates or []),
    }
    if synthetic:
        state["synthetic"] = True
    write_room_json_atomic(room_dir, state)
    return room_dir


def _two_guest_turns() -> list[dict[str, Any]]:
    return [
        {"kind": "ask", "speaker": "claude", "session_id": "sid-c1", "model": "claude-opus-4-6", "answer": "PRIVATE_ANSWER_A"},
        {"kind": "ask", "speaker": "codex", "session_id": "sid-x1", "model": "gpt-5.4", "answer": "PRIVATE_ANSWER_B"},
    ]


def test_empty_report_missing_and_empty_state_root(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    rep_missing = build_outcome_report(missing)
    assert rep_missing["status"] == "ok" and rep_missing["empty"] is True
    assert rep_missing["providers_called"] == 0 and rep_missing["conversations_exported"] is False
    assert rep_missing["state_root_exists"] is False and rep_missing["denominators"]["real_cases"] == 0
    assert rep_missing["outcomes"] == {"changed": 0, "confirmed": 0, "unknown": 0}
    assert rep_missing["calls"]["total"] == 0 and rep_missing["errors"]["total"] == 0
    assert rep_missing["skips"]["total"] == 0 and rep_missing["capped_runs"] == 0

    empty_root = _make_private_state_root(tmp_path)
    rep_empty = build_outcome_report(empty_root)
    assert rep_empty["empty"] is True and rep_empty["state_root_exists"] is True
    assert rep_empty["denominators"]["total_rooms_scanned"] == 0


def test_sensitivity_all_three_evidence_kinds_confirmed_unknown_and_no_export(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "storage.py").write_text("import sqlite3\nconn = sqlite3.connect('app.db')\n", encoding="utf-8")
    state_root = _make_private_state_root(tmp_path)

    # Case 1: command evidence after initial unknown -> case counted ONCE as changed.
    _write_room(
        state_root, "case-cmd-01", repo,
        turns_spec=_two_guest_turns() + [
            {"kind": "follow", "speaker": "codex", "session_id": "sid-x1", "model": "gpt-5.4", "answer": "Add busy_timeout"},
        ],
    )
    record_case_outcome("case-cmd-01", repo, decision="Investigating.", outcome="unknown", evidence_turn_seqs=[1, 2], state_root=state_root)
    record_case_outcome(
        "case-cmd-01", repo, decision="PRIVATE_DECISION_TEXT: Keep SQLite with busy_timeout=5000.",
        outcome="changed", host_evidence=VALID_CMD_EVIDENCE, evidence_turn_seqs=[1, 2, 3], state_root=state_root,
    )

    # Case 2: file_inspection evidence (auto-hashed from real repo file) -> changed.
    _write_room(state_root, "case-file-02", repo, turns_spec=_two_guest_turns())
    fi_entry = record_case_outcome(
        "case-file-02", repo, decision="Set busy_timeout in storage.py.",
        outcome="changed",
        host_evidence={"kind": "file_inspection", "path": "storage.py", "line": 2, "observed": "connect lacks timeout"},
        evidence_turn_seqs=[1, 2], state_root=state_root,
    )
    assert len(fi_entry["host_evidence"]["sha256"]) == 64

    # Case 3: candidate_check evidence bound to staged_verified candidate -> changed.
    _write_room(
        state_root, "case-cand-03", repo, turns_spec=_two_guest_turns(),
        candidates=[{"candidate_id": "cand-ok-1", "status": "staged_verified", "host_check_verified": True, "applied": False}],
    )
    record_case_outcome(
        "case-cand-03", repo, decision="Adopt staged candidate.",
        outcome="changed",
        host_evidence={"kind": "candidate_check", "candidate_id": "cand-ok-1", "observed": "staged diff verified"},
        state_root=state_root,
    )

    # Case 4: confirmed (no host evidence required).
    _write_room(state_root, "case-confirm-04", repo, turns_spec=_two_guest_turns())
    record_case_outcome("case-confirm-04", repo, decision="Keep current cache.", outcome="confirmed", state_root=state_root)

    # Case 5: open room with no decision -> unknown.
    _write_room(state_root, "case-open-05", repo, turns_spec=_two_guest_turns())

    report = build_outcome_report(state_root)
    assert report["empty"] is False
    assert report["denominators"]["real_cases"] == 5
    assert report["denominators"]["known_outcomes"] == 4
    assert report["counts"]["real_comparisons"] == 5
    assert report["counts"]["decisions_with_host_evidence"] == 3
    assert report["outcomes"] == {"changed": 3, "confirmed": 1, "unknown": 1}

    raw_json = json.dumps(report)
    raw_md = format_report_markdown(report)
    for secret in ("SENSITIVE_PROMPT_CANARY", "PRIVATE_ANSWER_A", "PRIVATE_ANSWER_B", "PRIVATE_DECISION_TEXT", "PRIVATE_EVIDENCE_CANARY"):
        assert secret not in raw_json and secret not in raw_md


def test_structured_evidence_rejects_prose_agreement_and_bypass_matrix(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "app.py").write_text("line1\nline2\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (repo / "escape_link.txt").symlink_to(outside)
    state_root = _make_private_state_root(tmp_path)
    room_dir = _write_room(
        state_root, "case-bypass-01", repo, turns_spec=_two_guest_turns(),
        candidates=[
            {"candidate_id": "cand-unverified", "status": "staged_unverified", "host_check_verified": False},
            {"candidate_id": "cand-rejected", "status": "rejected", "host_check_verified": False},
        ],
    )

    # Bypass class 1: raw prose strings (including every prior reviewer bypass).
    bad_evidence_inputs: list[Any] = [
        None, "", "All guests agreed", "All guests agreed.", "Not verified",
        "2/2 guests recommended SQLite", "No tests were run", "I will run pytest tomorrow",
        "Could not reproduce locally", ["pytest"], 42,
        # Bypass class 2: unknown/agreement evidence kinds.
        {"kind": "agreement", "observed": "all agreed"},
        {"kind": "consensus", "guests": ["claude", "codex"]},
        # Bypass class 3: malformed command evidence.
        {"kind": "command", "argv": "pytest", "exit_code": 0, "observed": "ok"},
        {"kind": "command", "argv": [], "exit_code": 0, "observed": "ok"},
        {"kind": "command", "argv": ["I will run pytest tomorrow"], "exit_code": 0, "observed": "ok"},
        {"kind": "command", "argv": ["-v"], "exit_code": 0, "observed": "ok"},
        {"kind": "command", "argv": ["pytest"], "exit_code": None, "observed": "pending"},
        {"kind": "command", "argv": ["pytest"], "exit_code": True, "observed": "ok"},
        {"kind": "command", "argv": ["pytest"], "exit_code": "0", "observed": "ok"},
        {"kind": "command", "argv": ["pytest"], "exit_code": 999, "observed": "ok"},
        {"kind": "command", "argv": ["pytest"], "exit_code": 0, "observed": "   "},
        {"kind": "command", "argv": ["pytest"], "exit_code": 0, "observed": "ok", "extra": 1},
        # Bypass class 4: invalid/unverified file_inspection evidence.
        {"kind": "file_inspection", "path": "missing.py", "line": 1, "observed": "ok"},
        {"kind": "file_inspection", "path": "../outside.txt", "line": 1, "observed": "ok"},
        {"kind": "file_inspection", "path": "escape_link.txt", "line": 1, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 0, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": True, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 99, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 1, "sha256": "0" * 64, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 1, "sha256": None, "observed": "ok"},
        # Bypass class 5: missing or unverified candidate_check evidence.
        {"kind": "candidate_check", "candidate_id": "cand-missing", "observed": "ok"},
        {"kind": "candidate_check", "candidate_id": "cand-unverified", "observed": "ok"},
        {"kind": "candidate_check", "candidate_id": "cand-rejected", "observed": "ok"},
    ]
    for bad in bad_evidence_inputs:
        with pytest.raises(CouncilInputError):
            record_case_outcome(
                "case-bypass-01", repo, decision="Switch", outcome="changed",
                host_evidence=bad, state_root=state_root,
            )

    # Also prove on-disk tampered room.json demotes every bypass class to unknown.
    room_json = room_dir / "room.json"
    tampered_cases: list[Any] = [
        "All guests agreed.", "Not verified", "2/2 guests recommended SQLite",
        "No tests were run", "I will run pytest tomorrow",
        {"kind": "agreement", "observed": "2/2"},
        {"kind": "command", "argv": ["pytest"], "exit_code": True, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 1, "sha256": None, "observed": "ok"},
        {"kind": "file_inspection", "path": "app.py", "line": 1, "sha256": "not-hex", "observed": "ok"},
        {"kind": "candidate_check", "candidate_id": "cand-unverified", "observed": "ok"},
    ]
    for tampered_ev in tampered_cases:
        state = json.loads(room_json.read_text(encoding="utf-8"))
        state["host_decisions"] = [{
            "seq": 1, "timestamp": "2026-12-18T18:01:00Z", "decision": "Switch",
            "analysis": "", "evidence_turn_seqs": [1, 2], "unresolved_disputes": [],
            "outcome": "changed", "host_evidence": tampered_ev,
        }]
        write_room_json_atomic(room_dir, state)
        report = build_outcome_report(state_root)
        assert report["outcomes"] == {"changed": 0, "confirmed": 0, "unknown": 1}
        assert report["counts"]["decisions_with_host_evidence"] == 0
        assert report["errors"]["unverified_change_demoted"] == 1


def test_missing_or_empty_decision_never_counts_as_verified_outcome(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    state_root = _make_private_state_root(tmp_path)
    room_dir = _write_room(state_root, "case-empty-dec", repo, turns_spec=_two_guest_turns())

    with pytest.raises(CouncilInputError, match="decision"):
        record_case_outcome(
            "case-empty-dec", repo, decision="   ", outcome="changed",
            host_evidence=VALID_CMD_EVIDENCE, state_root=state_root,
        )

    # Tampered room.json with missing, blank, or non-string decision must NEVER count as changed/confirmed.
    room_json = room_dir / "room.json"
    for bad_dec in (None, "", "   ", 123):
        for outcome_name, expect_demoted in (("changed", 1), ("confirmed", 0)):
            state = json.loads(room_json.read_text(encoding="utf-8"))
            entry: dict[str, Any] = {
                "seq": 1, "timestamp": "2026-12-18T18:01:00Z", "analysis": "",
                "evidence_turn_seqs": [1, 2], "unresolved_disputes": [],
                "outcome": outcome_name,
                "host_evidence": VALID_CMD_EVIDENCE if outcome_name == "changed" else None,
            }
            if bad_dec is not None:
                entry["decision"] = bad_dec
            state["host_decisions"] = [entry]
            write_room_json_atomic(room_dir, state)
            report = build_outcome_report(state_root)
            assert report["outcomes"] == {"changed": 0, "confirmed": 0, "unknown": 1}
            assert report["denominators"]["known_outcomes"] == 0
            assert report["counts"]["decisions_with_host_evidence"] == 0
            assert report["errors"]["unverified_change_demoted"] == expect_demoted

    # Newer unclassified host decision supersedes earlier verified changed decision.
    state = json.loads(room_json.read_text(encoding="utf-8"))
    state["host_decisions"] = []
    write_room_json_atomic(room_dir, state)
    record_case_outcome(
        "case-empty-dec", repo, decision="Adopt WAL.", outcome="changed",
        host_evidence=VALID_CMD_EVIDENCE, evidence_turn_seqs=[1, 2], state_root=state_root,
    )
    assert build_outcome_report(state_root)["outcomes"] == {"changed": 1, "confirmed": 0, "unknown": 0}
    record_host_decision(
        "case-empty-dec", repo, decision="Reopening WAL decision after regression.",
        evidence_turn_seqs=[1, 2], state_root=state_root,
    )
    report = build_outcome_report(state_root)
    assert report["outcomes"] == {"changed": 0, "confirmed": 0, "unknown": 1}
    assert report["denominators"]["known_outcomes"] == 0
    assert report["counts"]["decisions_with_host_evidence"] == 0


def test_unresolved_disputes_count_both_debates_and_latest_host_decision(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    state_root = _make_private_state_root(tmp_path)

    # Room 1: host decision with 2 unresolved disputes and NO debate.
    _write_room(state_root, "case-host-disputes", repo, turns_spec=_two_guest_turns())
    record_case_outcome(
        "case-host-disputes", repo, decision="Holding on NFS locks.", outcome="unknown",
        unresolved_disputes=["PRIVATE_DISPUTE_CANARY: NFS WAL behavior", "Backup snapshot lock"],
        state_root=state_root,
    )
    rep1 = build_outcome_report(state_root)
    assert rep1["unresolved_disputes"] == 2
    assert "PRIVATE_DISPUTE_CANARY" not in json.dumps(rep1)
    assert "PRIVATE_DISPUTE_CANARY" not in format_report_markdown(rep1)

    # Room 2: 1 debate with 2 unresolved disputes + 1 host-decision unresolved dispute -> 3 total.
    _write_room(
        state_root, "case-both-disputes", repo, turns_spec=_two_guest_turns(),
        debates=[{
            "debate_id": "debate-001", "stop_reason": "round_cap", "max_rounds": 2, "rounds_completed": 2,
            "unresolved_disputes": [
                {"guest": "claude", "turn_seq": 3, "status": "ok", "position": "A"},
                {"guest": "codex", "turn_seq": 4, "status": "ok", "position": "B"},
            ],
        }],
    )
    record_host_decision(
        "case-both-disputes", repo, decision="Needs follow-up check.",
        unresolved_disputes=["Still need benchmark under 8 writers"], state_root=state_root,
    )
    assert build_outcome_report(state_root)["unresolved_disputes"] == 5

    # Superseding decision on Room 1 clears its host unresolved disputes (2 -> 0, leaving 3 from Room 2).
    record_case_outcome(
        "case-host-disputes", repo, decision="Settled local disk only.", outcome="changed",
        host_evidence=VALID_CMD_EVIDENCE, unresolved_disputes=[], state_root=state_root,
    )
    assert build_outcome_report(state_root)["unresolved_disputes"] == 3


def test_fd_cleanup_synthetic_exclusion_errors_skips_builds_and_capped_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    state_root = _make_private_state_root(tmp_path)

    # Unsafe-permission room must be skipped without leaking file descriptors.
    bad_room = _write_room(state_root, "case-unsafe-perm", repo, turns_spec=_two_guest_turns()[:1])
    os.chmod(bad_room / "room.json", 0o644)
    opened_fds: list[int] = []
    closed_fds: list[int] = []
    real_open, real_close = os.open, os.close

    def _track_open(*args: Any, **kwargs: Any) -> int:
        fd = real_open(*args, **kwargs)
        opened_fds.append(fd)
        return fd

    def _track_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", _track_open)
    monkeypatch.setattr(os, "close", _track_close)
    data, err = _read_room_readonly(bad_room)
    monkeypatch.undo()
    assert data is None and err == "unsafe_room_permissions"
    assert opened_fds and set(opened_fds) == set(closed_fds)

    # Real case with debate round_cap, turn error, staged_verified build, rejected build.
    _write_room(
        state_root, "real-full-01", repo,
        turns_spec=[
            {"kind": "ask", "speaker": "claude", "session_id": "sid-c1", "model": "claude-opus-4-6"},
            {"kind": "ask", "speaker": "codex", "session_id": "sid-x1", "model": "gpt-5.4"},
            {"kind": "debate", "speaker": "claude", "session_id": "sid-c1", "model": "claude-opus-4-6"},
            {"kind": "debate", "speaker": "codex", "session_id": "sid-x1", "model": "gpt-5.4", "status": "error", "error_kind": "timeout", "error": "timed out"},
        ],
        debates=[{
            "debate_id": "debate-001", "stop_reason": "round_cap", "max_rounds": 2, "rounds_completed": 2,
            "unresolved_disputes": [{"guest": "claude", "turn_seq": 3, "status": "ok", "position": "A"}],
        }],
        candidates=[
            {"candidate_id": "cand-1", "status": "staged_verified", "host_check_verified": True, "applied": False},
            {"candidate_id": "cand-2", "status": "rejected", "host_check_verified": False, "applied": False},
        ],
    )
    _write_room(state_root, "flagged-demo", repo, turns_spec=_two_guest_turns()[:1], synthetic=True)
    _write_room(state_root, "probe-s04-abc", repo, turns_spec=_two_guest_turns()[:1])
    corrupt_dir = state_root / "corrupt-room"
    corrupt_dir.mkdir(mode=0o700)
    os.chmod(corrupt_dir, 0o700)
    bad_json = corrupt_dir / "room.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    os.chmod(bad_json, 0o600)
    (state_root / "link-entry").symlink_to(repo)

    report = build_outcome_report(state_root)
    assert report["denominators"]["total_rooms_scanned"] == 5
    assert report["denominators"]["excluded_synthetic_cases"] == 2
    assert report["denominators"]["real_cases"] == 1
    assert report["counts"]["real_comparisons"] == 1
    assert report["counts"]["confirmed_targeted_replies"] == 1
    assert report["denominators"]["targeted_reply_attempts"] == 2
    assert report["counts"]["isolated_builds"] == 1 and report["counts"]["verified_isolated_builds"] == 1
    assert report["calls"] == {"ask": 2, "follow": 0, "debate": 2, "build": 2, "total": 6}
    assert report["errors"]["turn_errors"] == 1 and report["errors"]["build_errors"] == 1 and report["errors"]["total"] == 2
    assert report["capped_runs"] == 1 and report["unresolved_disputes"] == 1
    assert report["skips"]["total"] == 5
    assert report["skips"]["by_reason"]["unsafe_room_permissions"] == 1
    assert report["skips"]["by_reason"]["marked_synthetic"] == 1
    assert report["skips"]["by_reason"]["synthetic_prefix"] == 1
    assert report["skips"]["by_reason"]["corrupt_room_json"] == 1
    assert report["skips"]["by_reason"]["symlink_skipped"] == 1


def test_cli_decision_evidence_disputes_report_and_permission_refusal(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    state_root = _make_private_state_root(tmp_path)
    _write_room(state_root, "cli-room-01", repo, turns_spec=_two_guest_turns())
    out_md = tmp_path / "summary.md"

    # CLI rejects free-text prose --host-evidence for changed outcome.
    for prose in ("All guests agreed.", "2/2 guests recommended SQLite", "No tests were run", "I will run pytest tomorrow"):
        bad_cli = subprocess.run(
            [
                sys.executable, str(SCRIPT_DIR / "council.py"), "--room", "cli-room-01",
                "--repo-root", str(repo), "--state-root", str(state_root),
                "--record-decision", "Switch", "--outcome", "changed", "--host-evidence", prose,
            ],
            capture_output=True, text=True, check=False,
        )
        assert bad_cli.returncode == 2

    # CLI accepts structured JSON --host-evidence and --unresolved-dispute.
    ok_cli = subprocess.run(
        [
            sys.executable, str(SCRIPT_DIR / "council.py"), "--room", "cli-room-01",
            "--repo-root", str(repo), "--state-root", str(state_root),
            "--record-decision", "Keep SQLite with WAL.", "--outcome", "changed",
            "--host-evidence", json.dumps(VALID_CMD_EVIDENCE),
            "--unresolved-dispute", "NFS write lock not tested",
        ],
        capture_output=True, text=True, check=False,
    )
    assert ok_cli.returncode == 0, ok_cli.stderr

    proc_json = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "council.py"), "report", "--state-root", str(state_root)],
        capture_output=True, text=True, check=False,
    )
    assert proc_json.returncode == 0, proc_json.stderr
    data = json.loads(proc_json.stdout)
    assert data["outcomes"] == {"changed": 1, "confirmed": 0, "unknown": 0}
    assert data["unresolved_disputes"] == 1

    proc_md = subprocess.run(
        [
            sys.executable, str(SCRIPT_DIR / "council.py"), "report",
            "--state-root", str(state_root), "--markdown", "--out-file", str(out_md),
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert "# Council Local Outcome Report" in out_md.read_text(encoding="utf-8")

    os.chmod(state_root, 0o755)
    with pytest.raises(PrivacyGateError, match="unsafe mode"):
        build_outcome_report(state_root)
    assert council.main(["report", "--state-root", str(state_root)]) == 2


def _make_design_spec(base: Path, name: str, *, goal: str, options: list[str]) -> Path:
    spec = base / name / "spec.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(json.dumps({
        "slug": name, "goal": goal,
        "design_comparison": {"question": f"Compare options for {name}", "options": options},
    }), encoding="utf-8")
    return spec


def _write_failing_guest(path: Path) -> str:
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('simulated provider failure\\n')\nsys.exit(1)\n", encoding="utf-8")
    os.chmod(path, 0o700)
    return str(path)


def _make_dir_0700(path: Path) -> Path:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _setup_policy_auto_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path, str, str]:
    xdg_state = _make_dir_0700(tmp_path / "xdg-home")
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg_state))
    default_root = room.default_state_root()
    assert str(default_root).startswith(str(xdg_state))
    repo = tmp_path / "clean-repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Clean Repo\nPlain text.\n", encoding="utf-8")
    ssot = tmp_path / "routing-ssot.yaml"
    ssot.write_text(
        "version: 49\ncouncil_auto_policy:\n  enabled: true\n"
        "  allowed_callers: [plan-builder, plan-execute, plan-harden, adversarial-review, worth-adopting, trust-review]\n"
        "  allowed_operations: [one_shot]\n  allowed_guests: [claude, codex]\n  require_strict_isolation: true\nproviders: {}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)
    log_file = tmp_path / "provider-calls.ndjson"
    ok_claude = _write_instrumented_guest(
        tmp_path / "ok-claude", guest="claude", model="claude-opus-5-5",
        log_file=log_file, reply_text="Private guest reply phrase that must never appear in reports.",
    )
    return default_root, repo, log_file, ok_claude, _write_failing_guest(tmp_path / "fail-claude")


def test_policy_auto_report_counts_completed_one_shots_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    default_root, repo, log_file, ok_claude, fail_claude = _setup_policy_auto_env(tmp_path, monkeypatch)

    # (a) Completed automatic one-shot using a custom absolute --budget-token path outside budgets/
    custom_budget = str(_make_dir_0700(tmp_path / "custom-budgets") / "custom-auto-run.json")
    spec_ok = _make_design_spec(tmp_path, "spec-ok", goal="Unique prompt phrase alpha for completed automatic one-shot", options=["Option alpha", "Option beta"])
    ok_res = dispatch_authorized_one_shot(
        caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec_ok,
        repo_root=repo, guests=["claude"], budget_token=custom_budget, executables={"claude": ok_claude},
    )
    assert ok_res["status"] == "ok" and ok_res["providers_called"] == 1 and len(_read_calls(log_file)) == 1

    # (b) Pre-reservation egress skip (0 provider calls, counted only in skipped_consultations)
    spec_skip = _make_design_spec(tmp_path, "spec-skip", goal="Internal Globex confidential forecast migration", options=["Option one", "Option two"])
    with pytest.raises(PrivacyGateError, match="denylist"):
        dispatch_authorized_one_shot(
            caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec_skip,
            repo_root=repo, guests=["claude"], budget_token="named-skip-budget", executables={"claude": ok_claude},
        )
    assert len(_read_calls(log_file)) == 1

    # (c) Failed provider call (counted only in failed_consultations; uses named token so budgets/ exists)
    spec_fail = _make_design_spec(tmp_path, "spec-fail", goal="Unique prompt phrase gamma for failed provider call", options=["Option gamma", "Option delta"])
    fail_res = dispatch_authorized_one_shot(
        caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec_fail,
        repo_root=repo, guests=["claude"], budget_token="named-fail-budget", executables={"claude": fail_claude},
    )
    assert fail_res["status"] == "error" and fail_res["providers_called"] == 1 and (default_root / "budgets").is_dir()

    # (d) Manual room (counted only in denominators.real_cases)
    _write_room(default_root, "manual-room-01", repo, turns_spec=_two_guest_turns())

    # (e) Synthetic events excluded: both synthetic=True dispatch and synthetic token prefix line
    spec_synth = _make_design_spec(tmp_path, "spec-synth", goal="Synthetic test run", options=["Synthetic A", "Synthetic B"])
    dispatch_authorized_one_shot(
        caller="plan-builder", trigger_kind="design_comparison", trigger_artifact=spec_synth,
        repo_root=repo, guests=["claude"], budget_token="named-synth-budget", executables={"claude": ok_claude}, synthetic=True,
    )
    with (default_root / AUTO_EVENTS_FILENAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "ts": "2026-12-19T00:00:00Z", "caller": "plan-builder", "dispatch_mode": "policy-auto",
            "trigger_kind": "design_comparison", "budget_token": "probe-prefix-run",
            "status": "ok", "providers_called": 1, "guests": ["claude"], "egress_cleared": True, "skip_reason": None, "synthetic": False,
        }) + "\n")

    # Build report via default_state_root() (state_root=None)
    report = build_outcome_report()
    assert report["empty"] is False
    assert report["denominators"]["real_cases"] == 1 and report["denominators"]["total_rooms_scanned"] == 1
    assert report["skips"]["total"] == 0
    assert "missing_room_json" not in report["skips"]["by_reason"] and "non_room_entry" not in report["skips"]["by_reason"]

    auto = report["automated_one_shots"]
    assert auto["completed_consultations"] == 1 and auto["failed_consultations"] == 1 and auto["skipped_consultations"] == 1
    assert auto["provider_calls"] == 2 and auto["skip_reasons"] == {"egress_refused": 1}
    assert auto["by_caller"] == {"plan-builder": {"completed": 1, "failed": 1, "skipped": 1, "provider_calls": 2}}

    raw_json, raw_md = json.dumps(report), format_report_markdown(report)
    assert "## Automated One-Shot Consultations" in raw_md
    for leak in ("Unique prompt phrase alpha", "Unique prompt phrase gamma", "Private guest reply phrase",
                 "SENSITIVE_PROMPT_CANARY", "PRIVATE_ANSWER_A", "PRIVATE_ANSWER_B", "Globex confidential"):
        assert leak not in raw_json and leak not in raw_md


def test_auto_events_empty_semantics_and_fail_closed_permissions(tmp_path: Path) -> None:
    state_root = _make_dir_0700(tmp_path / "empty-only-skip")
    ev_path = state_root / AUTO_EVENTS_FILENAME
    ev_path.write_text(json.dumps({
        "caller": "plan-harden", "status": "skipped", "providers_called": 0,
        "skip_reason": "egress_refused", "synthetic": False,
    }) + "\n", encoding="utf-8")
    os.chmod(ev_path, 0o600)
    rep_skip = build_outcome_report(state_root)
    assert rep_skip["empty"] is True
    assert rep_skip["automated_one_shots"]["skipped_consultations"] == 1

    # Adding a completed one-shot flips empty to False even with 0 manual rooms
    with ev_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "caller": "plan-harden", "status": "ok", "providers_called": 1,
            "skip_reason": None, "synthetic": False,
        }) + "\n")
    rep_ok = build_outcome_report(state_root)
    assert rep_ok["empty"] is False
    assert rep_ok["denominators"]["real_cases"] == 0
    assert rep_ok["automated_one_shots"]["completed_consultations"] == 1

    # Unsafe permissions (0644) refused fail-closed
    os.chmod(ev_path, 0o644)
    rep_perm = build_outcome_report(state_root)
    assert rep_perm["automated_one_shots"]["completed_consultations"] == 0
    assert rep_perm["skips"]["by_reason"]["unsafe_auto_events_permissions"] == 1

    # Symlinked auto_events.ndjson refused fail-closed
    sym_root = _make_dir_0700(tmp_path / "sym-events")
    target_ev = tmp_path / "outside-events.ndjson"
    target_ev.write_text('{"caller":"plan-builder","status":"ok","providers_called":1}\n', encoding="utf-8")
    os.chmod(target_ev, 0o600)
    (sym_root / AUTO_EVENTS_FILENAME).symlink_to(target_ev)
    rep_sym = build_outcome_report(sym_root)
    assert rep_sym["automated_one_shots"]["completed_consultations"] == 0
    assert rep_sym["skips"]["by_reason"]["symlink_auto_events"] == 1
