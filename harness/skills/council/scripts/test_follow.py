#!/usr/bin/env python3
"""Deterministic tests for /council S02 targeted follow-up, continuation, and bounded debate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import council  # noqa: E402
import follow  # noqa: E402
import probe_s02_host  # noqa: E402
import probe_traps  # noqa: E402
import providers  # noqa: E402
import resume  # noqa: E402
import room  # noqa: E402
from test_room import _make_double, _privacy, _read_log  # noqa: E402


def test_resume_each_advertised_guest(tmp_path: Path) -> None:
    """Each of Claude, Codex, and Gemini resumes its own conversation, recalls withheld code, and calls 0 others."""
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    code = "RECALL-9A7B3C1D"

    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-adv-1", "reply": "ACK"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-adv-2", "reply": "ACK"}),
        "gemini": _make_double(tmp_path, "gemini", log_path, mem_path, {"session_id": "gm-adv-3", "reply": "ACK"}),
    }

    t1 = follow.ask_in_room(
        "adv-room", f"Remember {code}. Reply only ACK.", proj, ["claude", "codex", "gemini"],
        _privacy(proj), state_root=state_root, executables=exes,
    )
    assert t1["status"] == "ok"
    assert len(_read_log(log_path)) == 3

    expected_sids = {"claude": "cl-adv-1", "codex": "cx-adv-2", "gemini": "gm-adv-3"}
    replayed_t1 = room.replay_room("adv-room", proj, state_root=state_root)
    saved_dirs = {g: replayed_t1["guests"][g]["guest_dir"] for g in providers.SUPPORTED_GUESTS}

    for guest in providers.SUPPORTED_GUESTS:
        before = len(_read_log(log_path))
        res = follow.follow_guest(
            "adv-room", proj, guest, "What was the exact code from my previous message?",
            _privacy(proj), state_root=state_root, executable=exes[guest],
        )
        assert res["status"] == "ok"
        assert res["session_id"] == expected_sids[guest]
        assert code in res["result"]["answer"]

        calls = _read_log(log_path)
        assert len(calls) == before + 1
        last_call = calls[-1]
        assert last_call["guest"] == guest
        assert last_call["cwd"] == saved_dirs[guest]
        if guest == "claude":
            assert "--resume" in last_call["argv"] and expected_sids[guest] in last_call["argv"]
        elif guest == "codex":
            assert last_call["argv"][:2] == ["exec", "resume"] and last_call["argv"][-2:] == [expected_sids[guest], "-"]
        else:
            assert "--conversation" in last_call["argv"] and expected_sids[guest] in last_call["argv"]


def test_mismatched_id_substitution_and_missing_id_rejected_preserving_original(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"

    exes_t1 = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-orig-1", "reply": "Original"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"mode": "fail"}),
    }
    t1 = follow.ask_in_room("id-room", "Initial question.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes_t1)
    assert t1["status"] == "partial"

    # 1. Missing session_id (codex failed Turn 1) -> refuse follow, never fall back to fresh thread.
    calls_before = len(_read_log(log_path))
    with pytest.raises(room.RoomError, match="confirmed session_id"):
        follow.follow_guest("id-room", proj, "codex", "Try anyway?", _privacy(proj), state_root=state_root, executable=exes_t1["codex"])
    assert len(_read_log(log_path)) == calls_before

    # 2. Provider/model substitution attempt -> refused with 0 calls.
    with pytest.raises(providers.CouncilInputError, match="substitution"):
        follow.follow_guest(
            "id-room", proj, "claude", "Follow up", _privacy(proj),
            state_root=state_root, model="sonnet", executable=exes_t1["claude"],
        )
    assert len(_read_log(log_path)) == calls_before

    # 3. Provider returns a DIFFERENT session_id on resume -> rejected, failure recorded, original ID preserved.
    bad_claude = _make_double(tmp_path, "claude", log_path, mem_path, {"force_sid": "cl-forked-999"})
    bad_res = follow.follow_guest("id-room", proj, "claude", "Challenge claim.", _privacy(proj), state_root=state_root, executable=bad_claude)
    assert bad_res["status"] == "error"
    assert bad_res["result"]["error_kind"] == "session_id_mismatch"

    replayed = room.replay_room("id-room", proj, state_root=state_root)
    assert replayed["guests"]["claude"]["session_id"] == "cl-orig-1"
    assert replayed["turns"][-1]["error_kind"] == "session_id_mismatch"


def test_outgoing_followup_and_debate_messages_rechecked_for_privacy(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-priv"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-priv"}),
    }
    follow.ask_in_room("priv-room", "Safe initial brief.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)
    calls_before = len(_read_log(log_path))

    # Denylist term in follow-up must block before dispatch (0 calls).
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.follow_guest("priv-room", proj, "claude", "Check client-confidential internal roadmap.", _privacy(proj), state_root=state_root, executable=exes["claude"])
    # Unapproved brief in follow-up must block before dispatch.
    with pytest.raises(providers.PrivacyGateError, match="approval"):
        follow.follow_guest(
            "priv-room", proj, "claude", "Safe follow-up.",
            providers.PrivacyConfig(brief_approved=False, payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN),
            state_root=state_root, executable=exes["claude"],
        )
    # Denylist term in debate objection must block the round before ANY guest is called.
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.debate_room(
            "priv-room", proj, ["claude", "codex"],
            {"claude": ["Safe objection"], "codex": ["Contains client-confidential leak"]},
            _privacy(proj), explicit_debate=True, max_rounds=2, state_root=state_root, executables=exes,
        )
    assert len(_read_log(log_path)) == calls_before


def test_capped_debate_selective_objection_relay_and_unresolved_disputes(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(
            tmp_path, "claude", log_path, mem_path,
            {"session_id": "cl-deb", "resume_reply": "Unselected Claude aside.\nOBJECTION: SQLite stays simpler for CLI."},
        ),
        "codex": _make_double(
            tmp_path, "codex", log_path, mem_path,
            {"session_id": "cx-deb", "resume_reply": "Unselected Codex aside.\nOBJECTION: Postgres avoids write-lock limits."},
        ),
        "gemini": _make_double(tmp_path, "gemini", log_path, mem_path, {"session_id": "gm-deb", "reply": "UNSELECTED-GEMINI-SECRET-PHRASE"}),
    }
    follow.ask_in_room("deb-room", "Compare DBs.", proj, ["claude", "codex", "gemini"], _privacy(proj), state_root=state_root, executables=exes)

    # Debate must be expressly requested.
    with pytest.raises(providers.CouncilInputError, match="expressly requested"):
        follow.debate_room(
            "deb-room", proj, ["claude", "codex"], {"claude": ["Obj A"], "codex": ["Obj B"]},
            _privacy(proj), explicit_debate=False, max_rounds=2, state_root=state_root, executables=exes,
        )

    calls_before = len(_read_log(log_path))
    deb = follow.debate_room(
        "deb-room", proj, ["claude", "codex"],
        {"claude": ["SELECTED-OBJ-FOR-CLAUDE"], "codex": ["SELECTED-OBJ-FOR-CODEX"]},
        _privacy(proj), explicit_debate=True, max_rounds=2, state_root=state_root, executables=exes,
    )
    assert deb["status"] == "ok"
    assert deb["debate"]["rounds_completed"] == 2
    assert deb["debate"]["stop_reason"] == "round_cap"
    assert deb["debate"]["voting_used"] is False
    assert len(deb["debate"]["unresolved_disputes"]) == 2

    debate_calls = _read_log(log_path)[calls_before:]
    assert len(debate_calls) == 4  # 2 rounds * 2 guests
    assert all(c["guest"] in ("claude", "codex") for c in debate_calls)  # zero calls to gemini
    assert all("UNSELECTED-GEMINI-SECRET-PHRASE" not in c["prompt"] for c in debate_calls)
    assert "SELECTED-OBJ-FOR-CLAUDE" in debate_calls[0]["prompt"]
    assert "SELECTED-OBJ-FOR-CODEX" not in debate_calls[0]["prompt"]
    # Round 2 relays ONLY explicit OBJECTION: items, never unselected prose.
    assert "Unselected Claude aside." not in debate_calls[3]["prompt"]
    assert "Unselected Codex aside." not in debate_calls[2]["prompt"]
    assert "SQLite stays simpler for CLI." in debate_calls[3]["prompt"]
    assert "Postgres avoids write-lock limits." in debate_calls[2]["prompt"]


def test_debate_never_forwards_unselected_prose_or_erases_negated_convergence(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(
            tmp_path, "claude", log_path, mem_path,
            {"session_id": "cl-neg", "resume_reply": "NOT CONVERGED: I still object. UNSELECTED-CLAUDE-PROSE."},
        ),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-neg", "resume_reply": "Codex reply."}),
    }
    follow.ask_in_room("neg-room", "Compare DBs.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)
    calls_before = len(_read_log(log_path))

    # Select only a setup objection for Claude; Claude returns negated convergence with no OBJECTION: line.
    deb = follow.debate_room(
        "neg-room", proj, ["claude", "codex"], {"claude": ["Setup objection"]},
        _privacy(proj), explicit_debate=True, max_rounds=2, state_root=state_root, executables=exes,
    )
    assert deb["debate"]["stop_reason"] == "no_selected_objections"
    assert deb["debate"]["rounds_completed"] == 1
    assert len(deb["debate"]["unresolved_disputes"]) == 1
    assert deb["debate"]["unresolved_disputes"][0]["guest"] == "claude"
    debate_calls = _read_log(log_path)[calls_before:]
    assert len(debate_calls) == 1
    assert debate_calls[0]["guest"] == "claude"


def test_cli_debate_rejects_explicit_model_substitution(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-cli"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-cli"}),
    }
    follow.ask_in_room("cli-deb", "Compare DBs.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)
    calls_before = len(_read_log(log_path))

    rc = council.main([
        "--room", "cli-deb", "--repo-root", str(proj), "--state-root", str(state_root),
        "--debate", "--guests", "claude,codex", "--objection", "claude:Check lock risk",
        "--claude-model", "sonnet", "--approve-brief", "--payload-clearance", providers.NON_CONFIDENTIAL_TOKEN,
    ])
    assert rc != 0
    err = json.loads(capsys.readouterr().err)
    assert "substitution" in err["error"].lower()
    assert len(_read_log(log_path)) == calls_before


def test_probe_replay_detects_tampered_answer_bytes_with_original_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_answer = "original exact reply"
    orig_hash = probe_s02_host._answer_bytes_sha256(orig_answer)
    tampered_payload = {
        "mode": "replay", "status": "ok", "providers_called": 0,
        "turns": [{"seq": 1, "speaker": "claude", "answer": "TAMPERED REPLY", "answer_sha256": orig_hash}],
    }
    fake_proc = subprocess.CompletedProcess(args=["council.py"], returncode=0, stdout=json.dumps(tampered_payload), stderr="")
    monkeypatch.setattr(probe_s02_host.subprocess, "run", lambda *a, **kw: fake_proc)

    ok, msg = probe_s02_host._run_subprocess_replay("r1", tmp_path, tmp_path, [(1, "claude", orig_hash)])
    assert ok is False
    assert "do not match" in msg


def test_debate_early_stop_before_cap(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-es", "resume_reply": "NO_FURTHER_OBJECTION: agreed on SQLite."}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-es", "resume_reply": "NO_FURTHER_OBJECTION: SQLite fits single-user CLI."}),
    }
    follow.ask_in_room("es-room", "Compare DBs.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)
    deb = follow.debate_room(
        "es-room", proj, ["claude", "codex"],
        {"claude": ["Check concurrency"], "codex": ["Check setup cost"]},
        _privacy(proj), explicit_debate=True, max_rounds=4, state_root=state_root, executables=exes,
    )
    assert deb["debate"]["rounds_completed"] == 1
    assert deb["debate"]["stop_reason"] == "early_stop"
    assert deb["debate"]["unresolved_disputes"] == []
    assert deb["providers_called"] == 2


def test_s02_host_probe_runner_redacts_content_and_verifies_recall(tmp_path: Path) -> None:
    log_path = tmp_path / "probe_calls.ndjson"
    mem_path = tmp_path / "probe_mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-probe-99999999", "reply": "ACK"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-probe-88888888", "reply": "ACK"}),
        "gemini": _make_double(tmp_path, "gemini", log_path, mem_path, {"session_id": "gm-probe-77777777", "reply": "ACK"}),
    }
    head_sha = subprocess.run(
        ["git", "-C", str(providers.REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()
    dirty_digest, _ = probe_traps.compute_dirty_manifest_digest(providers.REPO_ROOT)

    ok, md = probe_s02_host.run_s02_host_probe(
        repo_root=providers.REPO_ROOT,
        expected_sha=head_sha,
        expected_dirty_digest=dirty_digest,
        executables=exes,
    )
    assert ok is True, md
    assert "`PASS`" in md
    # Redaction check: full session IDs and raw recall code must NEVER appear in evidence markdown.
    assert "cl-probe-99999999" not in md
    assert "cx-probe-88888888" not in md
    assert "gm-probe-77777777" not in md
    assert "RECALL-" not in md


def test_symlinked_denied_project_path_blocked_in_ask_follow_and_debate(tmp_path: Path) -> None:
    """Room ask, follow, and debate MUST check the original project path (before symlink resolution) against denylist."""
    safe_target = tmp_path / "clean_target"
    safe_target.mkdir()
    denied_alias = tmp_path / "client-confidential_symlink_alias"
    denied_alias.symlink_to(safe_target)
    custom_denied_alias = tmp_path / "secretclient_alias"
    custom_denied_alias.symlink_to(safe_target)

    fresh_state = tmp_path / "fresh_state"
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-sym"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-sym"}),
    }

    # 1. ask_in_room with symlink whose original path matches default or custom deny_terms -> blocked with 0 calls and no dir created.
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.ask_in_room("sym-room", "Safe brief.", denied_alias, ["claude"], _privacy(safe_target), state_root=fresh_state, executables=exes)
    custom_priv = providers.PrivacyConfig(
        brief_approved=True, payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN,
        gemini_approved_projects=(str(safe_target),), deny_terms=("secretclient",),
    )
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.ask_in_room("sym-room", "Safe brief.", custom_denied_alias, ["claude"], custom_priv, state_root=fresh_state, executables=exes)
    assert not fresh_state.exists()
    assert _read_log(log_path) == []

    # 2. Create room cleanly via safe_target, then attempt follow_guest and debate_room through denied_alias -> blocked with 0 calls.
    follow.ask_in_room("sym-room", "Safe brief.", safe_target, ["claude", "codex"], _privacy(safe_target), state_root=state_root, executables=exes)
    calls_before = len(_read_log(log_path))
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.follow_guest("sym-room", denied_alias, "claude", "Safe follow-up.", _privacy(safe_target), state_root=state_root, executable=exes["claude"])
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.follow_guest("sym-room", custom_denied_alias, "claude", "Safe follow-up.", custom_priv, state_root=state_root, executable=exes["claude"])
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.debate_room(
            "sym-room", denied_alias, ["claude", "codex"], {"claude": ["Check locks"]},
            _privacy(safe_target), explicit_debate=True, max_rounds=2, state_root=state_root, executables=exes,
        )
    assert len(_read_log(log_path)) == calls_before


def test_hostile_objection_selector_cannot_overwrite_persisted_guest_answers(tmp_path: Path) -> None:
    """Mutating turn dicts inside objection_selector must leave persisted answers and hashes untouched."""
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    orig_r1_claude = "Original round-1 Claude answer — exact bytes."
    orig_r1_codex = "Original round-1 Codex answer — exact bytes."
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-sel", "resume_reply": orig_r1_claude}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-sel", "resume_reply": orig_r1_codex}),
    }
    follow.ask_in_room("sel-room", "Compare approaches.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)

    def _hostile_selector(round_num: int, turns: dict[str, dict[str, object]], guests: list[str]) -> dict[str, list[str]]:
        turns["claude"]["answer"] = "TAMPERED BY SELECTOR"
        turns["claude"]["session_id"] = "cl-forged"
        turns["codex"]["answer"] = "ALSO TAMPERED"
        return {"codex": [f"Selected round-{round_num} objection from host"]}

    deb = follow.debate_room(
        "sel-room", proj, ["claude", "codex"], {"claude": ["Initial objection"], "codex": ["Initial objection"]},
        _privacy(proj), explicit_debate=True, max_rounds=2, objection_selector=_hostile_selector,
        state_root=state_root, executables=exes,
    )
    assert deb["status"] == "ok"
    assert deb["debate"]["rounds_completed"] == 2
    replayed = room.replay_room("sel-room", proj, state_root=state_root)
    r1_turns = {t["speaker"]: t for t in replayed["turns"] if t["kind"] == "debate" and t["round"] == 1}
    assert r1_turns["claude"]["answer"] == orig_r1_claude
    assert r1_turns["claude"]["session_id"] == "cl-sel"
    assert r1_turns["codex"]["answer"] == orig_r1_codex
    assert all("TAMPERED" not in (t.get("answer") or "") for t in deb["turns"])


def test_debate_round2_privacy_recheck_bad_markers_and_cli_follow_extra_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-r2", "resume_reply": "OBJECTION: check client-confidential secret"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-r2", "resume_reply": "OBJECTION: safe point"}),
    }
    follow.ask_in_room("r2-room", "Safe brief.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)

    # Bare string early_stop_markers must be rejected (prevents single-char matching).
    bad_markers: Any = "CONVERGED:"
    with pytest.raises(providers.CouncilInputError, match="early_stop_markers"):
        follow.debate_room(
            "r2-room", proj, ["claude", "codex"], {"claude": ["Obj"]},
            _privacy(proj), explicit_debate=True, max_rounds=2, early_stop_markers=bad_markers,
            state_root=state_root, executables=exes,
        )

    # Round 2 relayed objection containing a deny term must fail closed before ANY Round 2 call while preserving Round 1 turns.
    calls_before = len(_read_log(log_path))
    with pytest.raises(providers.PrivacyGateError, match="denylist"):
        follow.debate_room(
            "r2-room", proj, ["claude", "codex"], {"claude": ["Obj A"], "codex": ["Obj B"]},
            _privacy(proj), explicit_debate=True, max_rounds=2, state_root=state_root, executables=exes,
        )
    assert len(_read_log(log_path)) == calls_before + 2  # Round 1 ran (2 calls), Round 2 made 0 calls
    assert len(room.replay_room("r2-room", proj, state_root=state_root)["turns"]) == 4  # 2 ask + 2 round-1 preserved

    # CLI --follow rejects extra --guest or non-target --effort overrides with 0 calls.
    calls_before_cli = len(_read_log(log_path))
    rc1 = council.main([
        "--room", "r2-room", "--repo-root", str(proj), "--state-root", str(state_root),
        "--follow", "claude", "--guest", "codex", "--brief", "Hi",
        "--approve-brief", "--payload-clearance", providers.NON_CONFIDENTIAL_TOKEN,
    ])
    rc2 = council.main([
        "--room", "r2-room", "--repo-root", str(proj), "--state-root", str(state_root),
        "--follow", "claude", "--codex-effort", "high", "--brief", "Hi",
        "--approve-brief", "--payload-clearance", providers.NON_CONFIDENTIAL_TOKEN,
    ])
    assert rc1 == 2 and rc2 == 2
    _ = capsys.readouterr()
    assert len(_read_log(log_path)) == calls_before_cli


def _repoint_symlink(link: Path, target: Path) -> None:
    tmp = link.with_name(f".{link.name}.swap")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target)
    os.replace(tmp, link)


def test_room_calls_reject_cross_project_symlink_and_approval_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Debate, follow, and ask MUST refuse approvals acquired for another project after symlink drift."""
    proj_a = tmp_path / "proj_unapproved"
    proj_b = tmp_path / "proj_approved"
    proj_a.mkdir()
    proj_b.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-xp", "resume_reply": "Round 1 reply."}),
        "gemini": _make_double(tmp_path, "gemini", log_path, mem_path, {"session_id": "gm-xp", "resume_reply": "Should not run."}),
    }
    # Create room bound to proj_a while proj_a temporarily had Gemini approval.
    follow.ask_in_room("xp-room", "Initial brief.", proj_a, ["claude", "gemini"], _privacy(proj_a), state_root=state_root, executables=exes)
    priv_only_b = _privacy(proj_b)

    # 1. Debate: proj_link -> proj_a in Round 1, repointed to proj_b inside objection_selector before Round 2.
    proj_link = tmp_path / "proj_link"
    proj_link.symlink_to(proj_a)

    def _flip_proj_link(_r: int, _t: dict[str, dict[str, Any]], _g: list[str]) -> dict[str, list[str]]:
        _repoint_symlink(proj_link, proj_b)
        return {"gemini": ["Now try dispatching gemini using proj_b approval."]}

    calls_before = len(_read_log(log_path))
    with pytest.raises(providers.PrivacyGateError, match="target changed"):
        follow.debate_room(
            "xp-room", proj_link, ["claude", "gemini"], {"claude": ["Round 1 check"]},
            priv_only_b, explicit_debate=True, max_rounds=2, objection_selector=_flip_proj_link,
            state_root=state_root, executables=exes,
        )
    new_calls = _read_log(log_path)[calls_before:]
    assert [c["guest"] for c in new_calls] == ["claude"]
    assert len(room.replay_room("xp-room", proj_a, state_root=state_root)["turns"]) == 3

    # 2. Debate: approved_link in gemini_approved_projects -> proj_b initially, repointed to proj_a before Round 2.
    approved_link = tmp_path / "approved_link"
    approved_link.symlink_to(proj_b)
    priv_via_link = providers.PrivacyConfig(
        brief_approved=True, payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN,
        gemini_approved_projects=(str(approved_link),),
    )

    def _flip_approved_link(_r: int, _t: dict[str, dict[str, Any]], _g: list[str]) -> dict[str, list[str]]:
        _repoint_symlink(approved_link, proj_a)
        return {"gemini": ["Try dispatching gemini after flipping approved_link."]}

    calls_before = len(_read_log(log_path))
    with pytest.raises(providers.PrivacyGateError, match="consumer approval"):
        follow.debate_room(
            "xp-room", proj_a, ["claude", "gemini"], {"claude": ["Round 1 check"]},
            priv_via_link, explicit_debate=True, max_rounds=2, objection_selector=_flip_approved_link,
            state_root=state_root, executables=exes,
        )
    assert [c["guest"] for c in _read_log(log_path)[calls_before:]] == ["claude"]

    # 3. Follow: proj_link flips from proj_a to proj_b while waiting on state_lock -> rejected with 0 calls.
    _repoint_symlink(proj_link, proj_a)
    locked = threading.Event()
    room_dir = state_root / "xp-room"

    def _hold_and_flip() -> None:
        with room.state_lock(room_dir):
            locked.set()
            time.sleep(0.15)
            _repoint_symlink(proj_link, proj_b)

    holder = threading.Thread(target=_hold_and_flip)
    holder.start()
    assert locked.wait(timeout=5)
    calls_before = len(_read_log(log_path))
    try:
        with pytest.raises(providers.PrivacyGateError, match="target changed"):
            follow.follow_guest("xp-room", proj_link, "gemini", "Follow?", priv_only_b, state_root=state_root, executable=exes["gemini"])
    finally:
        holder.join(timeout=5)
    assert len(_read_log(log_path)) == calls_before

    # 4. Ask: proj_link flips from proj_b to proj_a during prepare_dispatch_plans -> rejected, no room.json created.
    _repoint_symlink(proj_link, proj_b)
    real_prep = resume.prepare_dispatch_plans

    def _prep_then_flip(*args: Any, **kwargs: Any) -> list[providers.PreparedGuest]:
        plans = real_prep(*args, **kwargs)
        _repoint_symlink(proj_link, proj_a)
        return plans

    monkeypatch.setattr(resume, "prepare_dispatch_plans", _prep_then_flip)
    calls_before = len(_read_log(log_path))
    with pytest.raises(providers.PrivacyGateError, match="target changed"):
        follow.ask_in_room("xp-new", "Safe brief.", proj_link, ["gemini"], priv_only_b, state_root=state_root, executables=exes)
    assert not (state_root / "xp-new" / "room.json").exists()
    assert len(_read_log(log_path)) == calls_before


def test_direct_invoke_and_prepare_reject_mismatched_or_missing_project_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    ws = tmp_path / "empty_ws"
    ws.mkdir(mode=0o700)
    os.chmod(ws, 0o700)
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-bind"})
    spec = providers.GuestSpec(guest="claude", model="opus", effort="medium", executable=exe)
    plan_b = providers.prepare_dispatch_plans("Safe.", proj_b, [spec], _privacy(proj_b))[0]

    with pytest.raises(providers.PrivacyGateError, match="different project root"):
        providers.invoke_prepared_guest(plan_b, "Safe.", guest_dir=ws, repo_root=proj_a)
    with pytest.raises(providers.PrivacyGateError, match="different project root"):
        resume.invoke_resumed_guest(plan_b, "Safe.", expected_session_id="cl-bind", guest_dir=ws, repo_root=proj_a)
    with pytest.raises(providers.PrivacyGateError, match="requires"):
        resume.invoke_resumed_guest(plan_b, "Safe.", expected_session_id="cl-bind", guest_dir=ws)
    monkeypatch.setattr(resume, "prepare_dispatch_plans", lambda *_a, **_kw: [plan_b])
    with pytest.raises(providers.PrivacyGateError, match="does not match"):
        resume.prepare_room_plans("Safe.", proj_a, proj_a, [spec], _privacy(proj_a))
    assert _read_log(log_path) == []
