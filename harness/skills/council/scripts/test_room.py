#!/usr/bin/env python3
"""Deterministic tests for /council S02 private room storage, locking, replay, and interruption."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import follow  # noqa: E402
import providers  # noqa: E402
import resume  # noqa: E402
import room  # noqa: E402

STATEFUL_DOUBLE_SRC = """#!{python_exe}
import fcntl, json, os, re, sys, time
from pathlib import Path

LOG_PATH = Path({log_path!r})
MEM_PATH = Path({mem_path!r})
LOCK_PATH = MEM_PATH.with_suffix(".lock")
CFG = json.loads({cfg_json!r})
GUEST = {guest!r}


def _with_lock(fn):
    with LOCK_PATH.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            return fn()
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


stdin_raw = sys.stdin.read()
if GUEST == "gemini":
    prompt = json.loads(stdin_raw.strip())["message"]["content"]
else:
    prompt = stdin_raw

argv = sys.argv[1:]
cwd = str(Path.cwd())


def _append_log():
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"guest": GUEST, "argv": argv, "cwd": cwd, "prompt": prompt}}) + "\\n")


_with_lock(_append_log)

delay = float(CFG.get("delay_s", 0.0))
if delay > 0:
    time.sleep(delay)

mode = CFG.get("mode", "ok")
if mode == "fail":
    sys.stderr.write("simulated guest failure\\n")
    sys.exit(7)

resume_sid = None
if GUEST == "claude" and "--resume" in argv:
    resume_sid = argv[argv.index("--resume") + 1]
elif GUEST == "codex" and len(argv) >= 4 and argv[0] == "exec" and argv[1] == "resume":
    resume_sid = argv[-2]
elif GUEST == "gemini" and "--conversation" in argv:
    resume_sid = argv[argv.index("--conversation") + 1]

if resume_sid:
    sid = CFG.get("force_sid", resume_sid)
    mem = _with_lock(lambda: json.loads(MEM_PATH.read_text(encoding="utf-8")) if MEM_PATH.exists() else {{}})
    rec = mem.get(resume_sid, {{}})
    reply = CFG.get("resume_reply") or f"resumed:{{rec.get('code', 'NONE')}}"
else:
    sid = CFG.get("session_id", f"{{GUEST}}-sid-001")
    m = re.search(r"RECALL-[A-F0-9]+", prompt)
    code_val = m.group(0) if m else ""

    def _save_mem():
        mem = json.loads(MEM_PATH.read_text(encoding="utf-8")) if MEM_PATH.exists() else {{}}
        mem[sid] = {{"code": code_val, "cwd": cwd}}
        tmp = MEM_PATH.with_name(f".{{MEM_PATH.name}}.{{os.getpid()}}.tmp")
        tmp.write_text(json.dumps(mem), encoding="utf-8")
        os.replace(tmp, MEM_PATH)

    _with_lock(_save_mem)
    reply = CFG.get("reply", f"Original reply from {{GUEST}} — café\\nline2")

if GUEST == "claude":
    out = {{
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": sid, "result": reply,
        "modelUsage": {{"claude-opus-5-5": {{"inputTokens": 1, "outputTokens": 1}}}},
    }}
    sys.stdout.write(json.dumps(out) + "\\n")
elif GUEST == "codex":
    out_file = Path(argv[argv.index("-o") + 1])
    out_file.write_text(reply, encoding="utf-8")
    events = [
        {{"type": "thread.started", "thread_id": sid, "model": "gpt-6.3-astra"}},
        {{"type": "turn.started", "thread_id": sid, "turn_id": "t1"}},
        {{"type": "item.completed", "thread_id": sid, "turn_id": "t1", "item": {{"id": "i1", "type": "agent_message", "text": reply, "model": "gpt-6.3-astra"}}}},
        {{"type": "turn.completed", "thread_id": sid, "turn_id": "t1", "model": "gpt-6.3-astra"}},
    ]
    sys.stdout.write("\\n".join(json.dumps(e) for e in events) + "\\n")
else:
    events = [
        {{"type": "init", "status": "OK", "conversation_id": sid}},
        {{"type": "assistant", "status": "COMPLETED", "role": "assistant", "conversation_id": sid, "model": "gemini-4-neon-high"}},
        {{"type": "result", "status": "SUCCESS", "subtype": "success", "role": "assistant", "conversation_id": sid, "model": "gemini-4-neon-high", "result": reply}},
    ]
    sys.stdout.write("\\n".join(json.dumps(e) for e in events) + "\\n")
sys.stdout.flush()
"""


def _make_double(
    tmp_path: Path, guest: str, log_path: Path, mem_path: Path, cfg: dict[str, Any] | None = None,
) -> str:
    cfg_digest = hashlib.sha256(json.dumps(cfg or {}, sort_keys=True).encode("utf-8")).hexdigest()[:8]
    exe = tmp_path / f"double_{guest}_{cfg_digest}.py"
    exe.write_text(
        STATEFUL_DOUBLE_SRC.format(
            python_exe=sys.executable,
            log_path=str(log_path),
            mem_path=str(mem_path),
            cfg_json=json.dumps(cfg or {}),
            guest=guest,
        ),
        encoding="utf-8",
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def _privacy(project: Path) -> providers.PrivacyConfig:
    return providers.PrivacyConfig(
        brief_approved=True,
        payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN,
        gemini_approved_projects=(str(project),),
    )


def _read_log(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    return [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_reopen_in_new_process_preserves_original_bytes_and_makes_zero_calls(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "private_state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exact_claude = "Claude verbatim reply — café\n\tindented line\nexact-bytes-42"
    exact_codex = "Codex verbatim reply — naïve\nline 2"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"reply": exact_claude, "session_id": "cl-100"}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"reply": exact_codex, "session_id": "cx-200"}),
    }

    ask_res = follow.ask_in_room(
        "room-bytes", "Compare SQLite and Postgres.", proj, ["claude", "codex"], _privacy(proj),
        state_root=state_root, executables=exes,
    )
    assert ask_res["status"] == "ok"
    assert len(_read_log(log_path)) == 2

    decision = room.record_host_decision(
        "room-bytes", proj, decision="Pick SQLite for local CLI.", analysis="Lower ops cost.",
        evidence_turn_seqs=[t["seq"] for t in ask_res["turns"]], state_root=state_root,
    )
    assert decision["seq"] == 1

    # Reopen in a fresh Python subprocess via council.py --replay and verify exact bytes + 0 provider calls.
    proc = subprocess.run(
        [
            sys.executable, str(SCRIPT_DIR / "council.py"),
            "--replay", "--room", "room-bytes", "--repo-root", str(proj), "--state-root", str(state_root),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    replayed = json.loads(proc.stdout)
    assert replayed["providers_called"] == 0
    assert len(_read_log(log_path)) == 2  # zero additional calls on replay
    by_speaker = {t["speaker"]: t for t in replayed["turns"]}
    assert by_speaker["claude"]["answer"].encode("utf-8") == exact_claude.encode("utf-8")
    assert by_speaker["codex"]["answer"].encode("utf-8") == exact_codex.encode("utf-8")
    # Host decision is kept strictly separate from guest turns.
    assert len(replayed["host_decisions"]) == 1
    assert replayed["host_decisions"][0]["decision"] == "Pick SQLite for local CLI."
    assert all(t["speaker"] in ("claude", "codex") for t in replayed["turns"])

    # Verify private 0700/0600 permissions on state directory and room.json.
    room_dir = state_root / "room-bytes"
    assert stat.S_IMODE(os.lstat(room_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(room_dir / "room.json").st_mode) == 0o600


def test_project_mismatch_and_state_inside_repo_rejected(tmp_path: Path) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {"claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-proj"})}

    # State root inside repository must be rejected fail-closed.
    with pytest.raises(providers.PrivacyGateError, match="outside"):
        follow.ask_in_room(
            "bad-loc", "Test brief.", proj_a, ["claude"], _privacy(proj_a),
            state_root=proj_a / ".council-state", executables=exes,
        )
    # Nonexistent state root beneath a symlink into the repository must be rejected BEFORE creating any directory.
    link_to_a = tmp_path / "link_to_proj_a"
    link_to_a.symlink_to(proj_a)
    with pytest.raises(providers.PrivacyGateError, match="outside"):
        follow.ask_in_room(
            "bad-loc-sym", "Test brief.", proj_a, ["claude"], _privacy(proj_a),
            state_root=link_to_a / "should-not-exist", executables=exes,
        )
    assert not (proj_a / "should-not-exist").exists()
    assert _read_log(log_path) == []

    # Create room bound to proj_a, then attempt replay and follow from proj_b.
    follow.ask_in_room("bound-room", "Test brief.", proj_a, ["claude"], _privacy(proj_a), state_root=state_root, executables=exes)
    with pytest.raises(room.RoomProjectMismatchError):
        room.replay_room("bound-room", proj_b, state_root=state_root)
    with pytest.raises(room.RoomProjectMismatchError):
        follow.follow_guest("bound-room", proj_b, "claude", "Follow up?", _privacy(proj_b), state_root=state_root, executable=exes["claude"])
    assert len(_read_log(log_path)) == 1


def test_concurrent_updates_serialize_without_lost_writes(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-conc", "delay_s": 0.15}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-conc", "delay_s": 0.15}),
    }
    follow.ask_in_room("conc-room", "Initial question.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)

    def _run_follow(guest: str, msg: str) -> dict[str, Any]:
        return follow.follow_guest(
            "conc-room", proj, guest, msg, _privacy(proj), state_root=state_root, executable=exes[guest],
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(_run_follow, "claude", "Follow-up 1"),
            pool.submit(_run_follow, "codex", "Follow-up 2"),
            pool.submit(room.record_host_decision, "conc-room", proj, decision="D1", state_root=state_root),
            pool.submit(room.record_host_decision, "conc-room", proj, decision="D2", state_root=state_root),
        ]
        for f in futs:
            f.result()

    replayed = room.replay_room("conc-room", proj, state_root=state_root)
    seqs = [t["seq"] for t in replayed["turns"]]
    assert seqs == [1, 2, 3, 4]
    assert len(replayed["host_decisions"]) == 2


def test_interrupted_call_marked_unknown_and_blocks_auto_resend_until_reconciled(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-int", "reply": "Turn 1 safe."}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"session_id": "cx-int", "reply": "Codex safe."}),
    }
    follow.ask_in_room("int-room", "Initial brief.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)

    # Simulate a process crash mid-call by leaving an in_flight entry in room.json while lock is released.
    room_dir = state_root / "int-room"
    with room.room_lock(room_dir):
        state = room.load_or_create_room_locked(room_dir, "int-room", proj.resolve(), create=False)
        room.begin_guest_call(
            state, guest="claude", kind="follow", prompt="Interrupted question",
            requested_model="opus", guest_dir=Path(state["guests"]["claude"]["guest_dir"]),
            expected_session_id="cl-int",
        )
        room.write_room_json_atomic(room_dir, state)

    # Reopening preserves completed Turn 1 turns and converts crashed in_flight -> unknown.
    replayed = room.replay_room("int-room", proj, state_root=state_root)
    assert len(replayed["turns"]) == 3
    assert replayed["turns"][0]["status"] == "ok"
    assert replayed["turns"][1]["status"] == "ok"
    assert replayed["turns"][2]["status"] == "unknown"
    assert replayed["turns"][2]["error_kind"] == "interrupted_unknown"
    assert replayed["turns"][2]["reconciled"] is False

    # Sending another follow-up to claude MUST fail closed (no automatic resend), while codex still works.
    calls_before = len(_read_log(log_path))
    with pytest.raises(room.PendingCallError):
        follow.follow_guest("int-room", proj, "claude", "Retry?", _privacy(proj), state_root=state_root, executable=exes["claude"])
    assert len(_read_log(log_path)) == calls_before

    # Explicit reconciliation unlocks claude with its original confirmed session_id preserved.
    rec = room.reconcile_pending_call("int-room", proj, "claude", resolution="keep_original", note="checked manually", state_root=state_root)
    assert rec["resolution"] == "keep_original"
    res = follow.follow_guest("int-room", proj, "claude", "Proceed after reconcile.", _privacy(proj), state_root=state_root, executable=exes["claude"])
    assert res["status"] == "ok"
    assert res["session_id"] == "cl-int"


def test_tampered_room_id_in_state_file_rejected(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {"claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-id-check"})}
    follow.ask_in_room("room-a", "Initial brief.", proj, ["claude"], _privacy(proj), state_root=state_root, executables=exes)
    calls_before = len(_read_log(log_path))

    # Tamper stored room_id inside room-a/room.json to point at another room identity.
    room_json = state_root / "room-a" / "room.json"
    data = json.loads(room_json.read_text(encoding="utf-8"))
    data["room_id"] = "room-other"
    room_json.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(room.RoomError, match="identity mismatch"):
        room.replay_room("room-a", proj, state_root=state_root)
    with pytest.raises(room.RoomError, match="identity mismatch"):
        follow.follow_guest("room-a", proj, "claude", "Follow up?", _privacy(proj), state_root=state_root, executable=exes["claude"])
    assert len(_read_log(log_path)) == calls_before


def test_populated_persistent_guest_dir_rejected_by_invoke_and_resume(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "secret.txt").write_text("source file", encoding="utf-8")
    non_empty_ws = tmp_path / "non_empty_ws"
    non_empty_ws.mkdir(mode=0o700)
    os.chmod(non_empty_ws, 0o700)
    (non_empty_ws / "stray.txt").write_text("not empty", encoding="utf-8")

    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-iso"})
    plan = providers.prepare_dispatch_plans(
        "Safe question.", proj, [providers.GuestSpec(guest="claude", model="opus", effort="medium", executable=exe)], _privacy(proj),
    )[0]

    with pytest.raises(providers.PrivacyGateError, match="empty|permissive|outside"):
        providers.invoke_prepared_guest(plan, "Safe question.", guest_dir=proj)
    with pytest.raises(providers.PrivacyGateError, match="empty"):
        providers.invoke_prepared_guest(plan, "Safe question.", guest_dir=non_empty_ws)
    with pytest.raises(providers.PrivacyGateError, match="empty"):
        resume.validate_guest_dir(non_empty_ws, repo_root=proj)
    # Empty 0700 directory that IS the approved project root must also be rejected even without repo_root kwarg.
    empty_proj = tmp_path / "empty_proj"
    empty_proj.mkdir(mode=0o700)
    os.chmod(empty_proj, 0o700)
    empty_plan = providers.prepare_dispatch_plans(
        "Safe question.", empty_proj,
        [providers.GuestSpec(guest="claude", model="opus", effort="medium", executable=exe)],
        _privacy(empty_proj),
    )[0]
    with pytest.raises(providers.PrivacyGateError, match="outside project root"):
        providers.invoke_prepared_guest(empty_plan, "Safe question.", guest_dir=empty_proj)
    assert _read_log(log_path) == []


def test_tampered_guest_session_model_dir_answer_and_pending_state_rejected(tmp_path: Path) -> None:
    """Canonical turn-ledger validation blocks every serialized state-tampering bypass with 0 calls."""
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exes = {
        "claude": _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-canon-1", "reply": "Exact Claude", "delay_s": 0.05}),
        "codex": _make_double(tmp_path, "codex", log_path, mem_path, {"mode": "fail"}),
    }
    follow.ask_in_room("canon-room", "Initial brief.", proj, ["claude", "codex"], _privacy(proj), state_root=state_root, executables=exes)
    room_json = state_root / "canon-room" / "room.json"
    clean_bytes = room_json.read_bytes()
    calls_before = len(_read_log(log_path))

    def _mutate_and_assert_rejected(mutator: Any, err_match: str) -> None:
        data = json.loads(clean_bytes.decode("utf-8"))
        mutator(data)
        room_json.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(room.RoomError, match=err_match):
            room.replay_room("canon-room", proj, state_root=state_root)
        with pytest.raises(room.RoomError, match=err_match):
            follow.follow_guest("canon-room", proj, "claude", "Follow up?", _privacy(proj), state_root=state_root, executable=exes["claude"])
        room_json.write_bytes(clean_bytes)

    # 1. Tamper ONLY guests[claude].session_id -> conflicts with confirmed turn ledger.
    _mutate_and_assert_rejected(lambda d: d["guests"]["claude"].update({"session_id": "cl-hijack-999"}), "conflicts with confirmed")
    # 2. Forge session_id on failed guest (codex) with no confirmed turn.
    _mutate_and_assert_rejected(lambda d: d["guests"]["codex"].update({"session_id": "cx-forged", "status": "ready"}), "no confirmed turn")
    # 3. Tamper guests[claude].requested_model -> conflicts with confirmed turn ledger.
    _mutate_and_assert_rejected(lambda d: d["guests"]["claude"].update({"requested_model": "sonnet"}), "conflicts with confirmed")
    # 4. Tamper guests[claude].guest_dir to point to codex's workspace.
    _mutate_and_assert_rejected(lambda d: d["guests"]["claude"].update({"guest_dir": d["guests"]["codex"]["guest_dir"]}), "guest_dir mismatch")
    def _idx(d: dict[str, Any], speaker: str) -> int:
        return next(i for i, t in enumerate(d["turns"]) if t["speaker"] == speaker)

    # 5. Tamper answer bytes without updating answer_sha256 -> replay integrity fails closed.
    _mutate_and_assert_rejected(lambda d: d["turns"][_idx(d, "claude")].update({"answer": "TAMPERED ANSWER"}), "answer integrity mismatch")
    # 6. Conflicting second confirmed turn for claude with a different session_id.
    def _add_conflicting_turn(d: dict[str, Any]) -> None:
        t2 = dict(d["turns"][_idx(d, "claude")])
        t2["seq"] = d["next_seq"]
        t2["session_id"] = "cl-other-2"
        d["turns"].append(t2)
        d["next_seq"] += 1
    _mutate_and_assert_rejected(_add_conflicting_turn, "conflicting confirmed session_id")
    # 7. Cross-guest shared session_id (codex claims claude's session_id).
    def _share_sid(d: dict[str, Any]) -> None:
        codex_i = _idx(d, "codex")
        t2 = dict(d["turns"][codex_i])
        t2["status"] = "ok"
        t2["model_verified"] = True
        t2["session_id"] = "cl-canon-1"
        t2["answer"] = "Codex fake"
        t2["answer_sha256"] = room._sha256_text("Codex fake")
        d["turns"][codex_i] = t2
        d["guests"]["codex"].update({"session_id": "cl-canon-1", "status": "ready"})
    _mutate_and_assert_rejected(_share_sid, "ambiguously shared")
    assert len(_read_log(log_path)) == calls_before


def test_turn1_interruption_abandon_guest_blocks_reask_and_follow(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    state_root = tmp_path / "state"
    log_path = tmp_path / "calls.ndjson"
    mem_path = tmp_path / "mem.json"
    exe = _make_double(tmp_path, "claude", log_path, mem_path, {"session_id": "cl-ab"})
    real_repo, real_state = room.resolve_private_state_root(proj, state_root)
    room_dir = room._room_dir_for(real_state, "ab-room")
    with room.state_lock(room_dir):
        state = room.load_or_create_room_locked(room_dir, "ab-room", real_repo, create=True)
        ws = room.ensure_guest_dir(room_dir, "claude")
        room.begin_guest_call(state, guest="claude", kind="ask", prompt="Hi", requested_model="opus", guest_dir=ws)
        room.write_room_json_atomic(room_dir, state)

    room.reconcile_pending_call("ab-room", proj, "claude", resolution="abandon_guest", note="do not retry", state_root=state_root)
    with pytest.raises(room.RoomError, match="abandoned"):
        follow.ask_in_room("ab-room", "Retry ask", proj, ["claude"], _privacy(proj), state_root=state_root, executables={"claude": exe})
    with pytest.raises(room.RoomError, match="abandoned"):
        follow.follow_guest("ab-room", proj, "claude", "Retry follow", _privacy(proj), state_root=state_root, executable=exe)
    assert _read_log(log_path) == []
