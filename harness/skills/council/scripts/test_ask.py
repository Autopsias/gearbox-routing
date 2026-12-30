#!/usr/bin/env python3
"""Tests for /council ASK behavior using executable test doubles."""
from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import council  # noqa: E402
import providers  # noqa: E402


DOUBLE_TEMPLATE = """#!{python_exe}
import json
import os
import subprocess
import sys
import time
from pathlib import Path

LOG_PATH = Path({log_path!r})
BEHAVIOR = json.loads({behavior_json!r})
GUEST = {guest!r}

mode = BEHAVIOR.get("mode", "ok")
if mode == "early_close":
    # Close stdin immediately WITHOUT reading, then emit a valid-looking reply and exit 0.
    sys.stdin.close()
    stdin_data = ""
else:
    stdin_data = sys.stdin.read()
cwd = Path.cwd()
cwd_entries = sorted(p.name for p in cwd.iterdir())
settings_snapshot = None
if "--settings" in sys.argv:
    idx = sys.argv.index("--settings") + 1
    if idx < len(sys.argv) and Path(sys.argv[idx]).is_file():
        settings_snapshot = json.loads(Path(sys.argv[idx]).read_text(encoding="utf-8"))

record = {{
    "guest": GUEST,
    "argv": sys.argv[1:],
    "stdin": stdin_data,
    "cwd": str(cwd),
    "cwd_entries": cwd_entries,
    "settings": settings_snapshot,
    "pid": os.getpid(),
}}
with LOG_PATH.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(record) + "\\n")

if mode == "early_close":
    reply = BEHAVIOR.get("reply", "Partial read reply.")
    sid = BEHAVIOR.get("session_id", "sess-early-1")
    payload = {{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": sid,
        "result": reply,
        "modelUsage": {{"claude-opus-5-5": {{"inputTokens": 1, "outputTokens": 1}}}},
    }}
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()
    sys.exit(0)
if mode == "orphan_child":
    child_pid_file = BEHAVIOR.get("child_pid_file")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    if child_pid_file:
        Path(child_pid_file).write_text(str(child.pid), encoding="utf-8")
    # Leader exits immediately while descendant keeps running.
    payload = {{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "sess-orphan-1",
        "result": "Leader done.",
        "modelUsage": {{"claude-opus-5-5": {{"inputTokens": 1, "outputTokens": 1}}}},
    }}
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()
    sys.exit(0)
if mode == "timeout":
    child_pid_file = BEHAVIOR.get("child_pid_file")
    if child_pid_file:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        Path(child_pid_file).write_text(str(child.pid), encoding="utf-8")
    time.sleep(30)
    sys.exit(0)
if mode == "overflow":
    sys.stdout.write("X" * int(BEHAVIOR.get("bytes", 65536)))
    sys.stdout.flush()
    if BEHAVIOR.get("stderr_bytes"):
        sys.stderr.write("Y" * int(BEHAVIOR["stderr_bytes"]))
        sys.stderr.flush()
    sys.exit(0)
if mode == "raw_bytes":
    sys.stdout.buffer.write(bytes.fromhex(BEHAVIOR["stdout_hex"]))
    sys.stdout.buffer.flush()
    sys.exit(0)
if mode == "nonzero":
    sys.stderr.write(BEHAVIOR.get("stderr", "simulated client failure"))
    sys.exit(int(BEHAVIOR.get("rc", 1)))
if mode == "raw_stdout":
    out_file = None
    if "-o" in sys.argv:
        out_file = Path(sys.argv[sys.argv.index("-o") + 1])
    if out_file is not None and "out_file_text" in BEHAVIOR:
        out_file.write_text(BEHAVIOR["out_file_text"], encoding="utf-8")
    sys.stdout.write(BEHAVIOR.get("stdout", ""))
    sys.exit(0)

reply = BEHAVIOR.get("reply", f"Healthy reply from {{GUEST}}.")
model = BEHAVIOR.get("actual_model")
sid = BEHAVIOR.get("session_id", f"sess-{{GUEST}}-123456")

if GUEST == "claude":
    payload = {{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": sid,
        "result": reply,
    }}
    if model is not None:
        payload["modelUsage"] = {{model: {{"inputTokens": 10, "outputTokens": 12}}}}
    sys.stdout.write(json.dumps(payload) + "\\n")
elif GUEST == "codex":
    out_file = Path(sys.argv[sys.argv.index("-o") + 1])
    out_file.write_text(reply, encoding="utf-8")
    ev1 = {{"type": "thread.started", "thread_id": sid}}
    if model is not None:
        ev1["model"] = model
    ev2 = {{"type": "turn.started"}}
    ev3 = {{"type": "item.completed", "item": {{"id": "item_1", "type": "agent_message", "text": reply}}}}
    ev4 = {{"type": "turn.completed"}}
    sys.stdout.write("\\n".join(json.dumps(e) for e in (ev1, ev2, ev3, ev4)) + "\\n")
elif GUEST == "gemini":
    ev1 = {{"type": "assistant", "conversation_id": sid, "text": reply}}
    ev2 = {{"type": "result", "status": "SUCCESS", "conversation_id": sid, "result": reply}}
    if model is not None:
        ev2["model"] = model
    sys.stdout.write(json.dumps(ev1) + "\\n" + json.dumps(ev2) + "\\n")
sys.exit(0)
"""


def make_clean_project(tmp_path: Path, name: str = "public-sample-project") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Public Sample\n", encoding="utf-8")
    return repo


def make_double(
    tmp_path: Path,
    guest: str,
    log_path: Path,
    behavior: dict[str, Any] | None = None,
) -> str:
    bin_dir = tmp_path / "doubles"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / f"fake_{guest}.py"
    exe.write_text(
        DOUBLE_TEMPLATE.format(
            python_exe=sys.executable,
            log_path=str(log_path),
            behavior_json=json.dumps(behavior or {}),
            guest=guest,
        ),
        encoding="utf-8",
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(exe)


def read_captures(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def approved_privacy(repo: Path, *, gemini_approved: bool = True) -> providers.PrivacyConfig:
    return providers.PrivacyConfig(
        brief_approved=True,
        payload_clearance_token=providers.NON_CONFIDENTIAL_TOKEN,
        gemini_approved_projects=(str(repo),) if gemini_approved else (),
    )


def test_healthy_control_all_three_guests_receive_identical_brief_in_separate_empty_dirs(
    tmp_path: Path,
) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"actual_model": "claude-opus-5-5", "session_id": "cl-001"}),
        "codex": make_double(tmp_path, "codex", log_path, {"actual_model": "gpt-6.3-astra", "session_id": "th-002"}),
        "gemini": make_double(tmp_path, "gemini", log_path, {"actual_model": "gemini-4-neon-high", "session_id": "ag-003"}),
    }
    brief = "Compare SQLite and PostgreSQL for a local single-user CLI tool."
    result = council.ask_council(
        brief,
        repo,
        ["claude", "codex", "gemini"],
        approved_privacy(repo),
        executables=exes,
    )
    assert result["mode"] == "ask"
    assert result["status"] == "ok"
    assert result["guests_requested"] == ["claude", "codex", "gemini"]
    assert result["succeeded_guests"] == ["claude", "codex", "gemini"]
    assert result["failed_guests"] == []
    assert result["can_grant_permission"] is False

    captures = {row["guest"]: row for row in read_captures(log_path)}
    assert set(captures.keys()) == {"claude", "codex", "gemini"}

    # Identical brief delivered via each client's required transport, never in argv
    assert captures["claude"]["stdin"] == brief
    assert captures["codex"]["stdin"] == brief
    agy_event = json.loads(captures["gemini"]["stdin"])
    assert agy_event == {"event": "user", "message": {"role": "user", "content": brief}}
    for guest, row in captures.items():
        assert all(brief not in arg for arg in row["argv"]), f"brief leaked into {guest} argv"
        assert row["cwd"] != str(repo.resolve())
        assert row["cwd_entries"] == []
    assert len({row["cwd"] for row in captures.values()}) == 3

    # Verified session IDs and actual models
    assert result["results"]["claude"]["session_id"] == "cl-001"
    assert result["results"]["codex"]["session_id"] == "th-002"
    assert result["results"]["gemini"]["session_id"] == "ag-003"
    for guest in ("claude", "codex", "gemini"):
        assert result["results"][guest]["model_verified"] is True
        assert result["results"][guest]["can_grant_permission"] is False


def test_no_guests_returns_preview_only_without_calling_any_provider(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        g: make_double(tmp_path, g, log_path)
        for g in ("claude", "codex", "gemini")
    }
    result = council.ask_council("Preview question.", repo, [], approved_privacy(repo), executables=exes)
    assert result["mode"] == "preview"
    assert result["status"] == "preview"
    assert result["providers_called"] == 0
    assert read_captures(log_path) == []


def test_duplicate_and_unknown_guests_are_rejected(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    with pytest.raises(providers.CouncilInputError, match="duplicate"):
        council.ask_council("Brief.", repo, ["claude", "claude"], approved_privacy(repo))
    with pytest.raises(providers.CouncilInputError, match="duplicate"):
        council.ask_council("Brief.", repo, ["claude,codex", "codex"], approved_privacy(repo))
    with pytest.raises(providers.CouncilInputError, match="unknown"):
        council.ask_council("Brief.", repo, ["claude", "llama"], approved_privacy(repo))


def test_partial_failure_preserves_successful_answers_and_never_retries_or_substitutes(
    tmp_path: Path,
) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"reply": "Claude answer.", "actual_model": "claude-opus-5-5"}),
        "codex": make_double(tmp_path, "codex", log_path, {"mode": "nonzero", "rc": 1, "stderr": "rate limit"}),
        "gemini": make_double(tmp_path, "gemini", log_path, {"reply": "Gemini answer.", "actual_model": "gemini-4-neon-high"}),
    }
    result = council.ask_council(
        "Brief for partial failure.",
        repo,
        ["claude", "codex", "gemini"],
        approved_privacy(repo),
        executables=exes,
    )
    assert result["status"] == "partial"
    assert result["succeeded_guests"] == ["claude", "gemini"]
    assert result["failed_guests"] == ["codex"]
    assert result["results"]["claude"]["answer"] == "Claude answer."
    assert result["results"]["gemini"]["answer"] == "Gemini answer."
    assert result["results"]["codex"]["status"] == "error"
    assert result["results"]["codex"]["error_kind"] == "nonzero_exit"

    # Exactly 1 call per guest (no silent retry or substitution)
    counts = [row["guest"] for row in read_captures(log_path)]
    assert counts.count("codex") == 1
    assert counts.count("claude") == 1
    assert counts.count("gemini") == 1


def test_timeout_kills_process_group_including_child_and_preserves_healthy_guest(
    tmp_path: Path,
) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    child_pid_file = tmp_path / "child.pid"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"reply": "Fast Claude answer.", "actual_model": "claude-opus-5-5"}),
        "codex": make_double(tmp_path, "codex", log_path, {"mode": "timeout", "child_pid_file": str(child_pid_file)}),
    }
    result = council.ask_council(
        "Brief for timeout test.",
        repo,
        ["claude", "codex"],
        approved_privacy(repo, gemini_approved=False),
        executables=exes,
        timeout_s=2,
    )
    assert result["status"] == "partial"
    assert result["results"]["claude"]["status"] == "ok"
    assert result["results"]["codex"]["status"] == "error"
    assert result["results"]["codex"]["error_kind"] == "timeout"
    if child_pid_file.exists():
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)


def test_output_limit_exceeded_is_stopped_cleanly(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"mode": "overflow", "bytes": 32768}),
    }
    result = council.ask_council(
        "Brief for output cap.",
        repo,
        ["claude"],
        approved_privacy(repo, gemini_approved=False),
        executables=exes,
        max_output_bytes=4096,
    )
    assert result["status"] == "error"
    assert result["results"]["claude"]["error_kind"] == "protocol_error"
    assert "exceeded limit" in result["results"]["claude"]["error"]


def test_empty_replies_and_tampered_events_are_rejected(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"

    cases = [
        # Empty replies
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "   ", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"   "}}\n{"type":"turn.completed"}\n', "out_file_text": "   "}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":""}\n'}),
        # Missing model metadata fails closed for ALL three providers
        ("claude", {"actual_model": None, "reply": "no model metadata"}),
        ("codex", {"actual_model": None, "reply": "no model metadata"}),
        ("gemini", {"actual_model": None, "reply": "no model metadata"}),
        # Substring / multi-model / conflicting-model bypasses rejected
        ("claude", {"actual_model": "not-opus", "reply": "substring bypass"}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}, "claude-haiku-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": "bad"}})}),
        ("codex", {"actual_model": "gpt-6.3-astra-mini", "reply": "suffix bypass"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed","model":"gpt-6.2-sol"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi","model":"gpt-6.2-sol"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("gemini", {"actual_model": "gemini-4-neon-high-lite", "reply": "suffix bypass"}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","model":"gemini-4-neon-high","text":"hi"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-low","result":"hi"}\n'}),
        # Claude strict error/subtype, NaN, bad session_id, invalid UTF-8 & duplicate-key bypasses
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": "true", "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": "false", "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": 0, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "errors": ["boom"], "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"mode": "raw_stdout", "stdout": '{"type":"result","subtype":"success","is_error":true,"is_error":false,"session_id":"s1","result":"ok","modelUsage":{"claude-opus-5-5":{}}}'}),
        ("claude", {"mode": "raw_stdout", "stdout": '{"type":"result","subtype":"success","is_error":false,"session_id":"--bad","result":"ok","modelUsage":{"claude-opus-5-5":{}}}'}),
        ("claude", {"mode": "raw_stdout", "stdout": '{"type":"result","subtype":"success","is_error":false,"session_id":"s1","result":"ok","cost":NaN,"modelUsage":{"claude-opus-5-5":{}}}'}),
        ("claude", {"mode": "raw_bytes", "stdout_hex": "fffe"}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        ("claude", {"actual_model": "claude-haiku-5-5", "reply": "wrong model"}),
        ("claude", {"mode": "raw_stdout", "stdout": json.dumps({"type": "result", "subtype": "success", "role": "user", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}})}),
        # Codex strict 4-phase FSM, turn/thread binding, item/role/status & duplicate-key bypasses
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"turn.completed","model":"gpt-6.3-astra"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"turn.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"notice","thread_id":"t1"}\n{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"item.completed","item":{"type":"agent_message","text":"early"}}\n{"type":"turn.started"}\n{"type":"turn.completed"}\n', "out_file_text": "early"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"item.completed","item":{"type":"agent_message","text":"no turn"}}\n{"type":"turn.completed"}\n', "out_file_text": "no turn"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","turn_id":"u0","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"--flag","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"thread.started","thread_id":"t1"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"turn.completed"}\n', "out_file_text": "unbound file"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed","thread_id":"t2"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started","turn_id":"u1"}\n{"type":"item.completed","turn_id":"u2","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed","turn_id":"u1"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started","turn_id":"u1"}\n{"type":"item.completed","turn_id":"u1","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed","turn_id":"u1"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","thread_id":"t2","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","role":"user","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","status":"in_progress","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"command_execution","text":"hi"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"turn.aborted"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"real answer"}}\n{"type":"turn.completed"}\n', "out_file_text": "tampered file"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed","is_error":"true"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"error","text":"oops"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        ("codex", {"mode": "raw_stdout", "stdout": '{"type":"thread.started","thread_id":"t1","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n', "out_file_text": "hi"}),
        # Gemini (agy) allowlist events, no user/fallback reply, terminal binding & duplicate-key bypasses
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","message":{"role":"user","content":"echoed brief"}}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","message":{"role":"assistant","content":"fallback only"}}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","text":"fallback text"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","content":"fallback content"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"a","response":"b"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","role":"user","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","message":{"role":"user","content":"u"},"result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","message":{"role":"user","content":"u"}}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"user","conversation_id":"c1","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","subtype":"error_max_turns","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"aborted","conversation_id":"c1"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"--remote-agent","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","message":{"role":"assistant","model":"gemini-4-neon-low"},"result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","model":"gemini-4-neon-high","text":"intermediate"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"","text":"stale"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","text":"hi"}\n{"type":"result","status":"SUCCESS","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","is_error":"true","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","error":"quota","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","status":"TIMED_OUT","conversation_id":"c1","text":"hi"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"ERROR","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"a"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"b"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","text":"hi"}\n{"type":"result","status":"SUCCESS","conversation_id":"c2","model":"gemini-4-neon-high","result":"hi"}\n'}),
        ("gemini", {"mode": "raw_stdout", "stdout": '{"type":"assistant","conversation_id":"c1","text":"hi"}\n{"type":"result","status":"ERROR","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n'}),
    ]
    for guest, behavior in cases:
        exe = make_double(tmp_path, guest, log_path, behavior)
        res = council.ask_council(
            "Brief for tamper check.",
            repo,
            [guest],
            approved_privacy(repo),
            executables={guest: exe},
        )
        assert res["status"] == "error", f"expected error for {guest} {behavior}"
        assert res["results"][guest]["error_kind"] == "protocol_error"


def test_protocol_per_event_status_role_and_model_contracts(tmp_path: Path) -> None:
    import protocol

    out_file = tmp_path / "reply.txt"
    out_file.write_text("hi", encoding="utf-8")
    bad_codex = [
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","status":"in_progress","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","status":"started","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","status":"ok","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"reasoning","status":"in_progress","text":"r"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.started","status":"completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","status":"completed","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started","status":"completed"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.started","item":{"type":"agent_message","role":"user","text":"hi"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1","role":"assistant","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1"}\n{"type":"turn.started"}\n{"type":"item.started","item":{"type":"agent_message","model":"gpt-6.3-astra"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
        '{"type":"thread.started","thread_id":"t1"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"reasoning","model":"gpt-6.3-astra","text":"r"}}\n{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}\n',
    ]
    for raw in bad_codex:
        with pytest.raises(protocol.ProviderProtocolError):
            protocol.parse_codex_output(raw, out_file, "gpt-6.3-astra")

    bad_agy = [
        '{"type":"tool_result","conversation_id":"c1","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"tool_result","conversation_id":"c1","status":"SUCCESS"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n',
        '{"type":"tool_use","conversation_id":"c1"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n',
        '{"type":"status","conversation_id":"c1","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"init","conversation_id":"c1","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"system","conversation_id":"c1","message":{"role":"system","model":"gemini-4-neon-high"}}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"status","conversation_id":"c1","message":{"role":"user","model":"gemini-4-neon-high"}}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"init","conversation_id":"c1","role":"user"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n',
        '{"type":"assistant","conversation_id":"c1","role":"user","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"assistant","conversation_id":"c1","message":{"model":"gemini-4-neon-high"}}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"assistant","conversation_id":"c1","status":"IN_PROGRESS","model":"gemini-4-neon-high"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","result":"hi"}\n',
        '{"type":"user","conversation_id":"c1","status":"SUCCESS"}\n{"type":"result","status":"SUCCESS","conversation_id":"c1","model":"gemini-4-neon-high","result":"hi"}\n',
    ]
    for raw in bad_agy:
        with pytest.raises(protocol.ProviderProtocolError):
            protocol.parse_agy_output(raw, "gemini-4-neon-high")


def test_model_choices_are_preserved_verbatim(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"actual_model": "claude-sonnet-5-5"}),
        "codex": make_double(tmp_path, "codex", log_path, {"actual_model": "gpt-6.2-sol"}),
        "gemini": make_double(tmp_path, "gemini", log_path, {"actual_model": "gemini-4-neon-medium"}),
    }
    res = council.ask_council(
        "Model preservation brief.",
        repo,
        ["claude", "codex", "gemini"],
        approved_privacy(repo),
        models={"claude": "sonnet", "codex": "gpt-6.2-sol", "gemini": "gemini-4-neon-medium"},
        executables=exes,
    )
    assert res["status"] == "ok"
    captures = {row["guest"]: row for row in read_captures(log_path)}
    assert captures["claude"]["argv"][captures["claude"]["argv"].index("--model") + 1] == "sonnet"
    assert captures["codex"]["argv"][captures["codex"]["argv"].index("-m") + 1] == "gpt-6.2-sol"
    assert captures["gemini"]["argv"][captures["gemini"]["argv"].index("--model") + 1] == "gemini-4-neon-medium"


def test_incomplete_stdin_and_codex_output_cap_and_orphan_cleanup(tmp_path: Path) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"

    # 1. Early-closing client on large brief triggers BrokenPipeError -> protocol_error
    early_exe = make_double(tmp_path, "claude", log_path, {"mode": "early_close"})
    large_brief = "A" * 262144
    res = council.ask_council(
        large_brief,
        repo,
        ["claude"],
        approved_privacy(repo, gemini_approved=False),
        executables={"claude": early_exe},
    )
    assert res["status"] == "error"
    assert res["results"]["claude"]["error_kind"] == "protocol_error"
    assert "incomplete stdin delivery" in res["results"]["claude"]["error"]

    # 2. Codex final output file exceeding max_output_bytes fails closed
    big_out_exe = make_double(
        tmp_path,
        "codex",
        log_path,
        {
            "mode": "raw_stdout",
            "stdout": '{"type":"thread.started","thread_id":"t1","model":"gpt-6.3-astra"}\n{"type":"turn.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"big"}}\n{"type":"turn.completed"}\n',
            "out_file_text": "Z" * 8192,
        },
    )
    res_big = council.ask_council(
        "Short brief.",
        repo,
        ["codex"],
        approved_privacy(repo, gemini_approved=False),
        executables={"codex": big_out_exe},
        max_output_bytes=4096,
    )
    assert res_big["status"] == "error"
    assert res_big["results"]["codex"]["error_kind"] == "protocol_error"
    assert "exceeded limit" in res_big["results"]["codex"]["error"]

    # 3. Orphan descendant left behind when leader exits is killed by PGID cleanup
    child_pid_file = tmp_path / "orphan.pid"
    orphan_exe = make_double(tmp_path, "claude", log_path, {"mode": "orphan_child", "child_pid_file": str(child_pid_file)})
    res_orphan = council.ask_council(
        "Short brief.",
        repo,
        ["claude"],
        approved_privacy(repo, gemini_approved=False),
        executables={"claude": orphan_exe},
    )
    assert res_orphan["status"] == "ok"
    assert child_pid_file.exists()
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_unexpected_worker_exception_preserves_sibling_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "captures.ndjson"
    exes = {
        "claude": make_double(tmp_path, "claude", log_path, {"actual_model": "claude-opus-5-5", "reply": "Survived."}),
        "codex": make_double(tmp_path, "codex", log_path, {"actual_model": "gpt-6.3-astra"}),
    }
    real_invoke = council.invoke_prepared_guest

    def _flaky_invoke(plan: providers.PreparedGuest, brief: str) -> providers.GuestResult:
        if plan.spec.guest == "codex":
            raise RuntimeError("unexpected worker crash")
        return real_invoke(plan, brief)

    monkeypatch.setattr(council, "invoke_prepared_guest", _flaky_invoke)
    res = council.ask_council(
        "Brief.",
        repo,
        ["claude", "codex"],
        approved_privacy(repo, gemini_approved=False),
        executables=exes,
    )
    assert res["status"] == "partial"
    assert res["results"]["claude"]["status"] == "ok"
    assert res["results"]["claude"]["answer"] == "Survived."
    assert res["results"]["codex"]["status"] == "error"


def test_healthy_protocol_variants_combined_cap_and_self_pgid_guard(tmp_path: Path) -> None:
    import proc_runner
    import protocol

    # Self-PGID guard must never terminate the caller's process group
    proc_runner._kill_process_group(os.getpgid(0))

    # Codex healthy control with matching turn_id + reasoning item
    out_file = tmp_path / "out.txt"
    out_file.write_text("bound reply", encoding="utf-8")
    codex_stream = "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "t-ok", "model": "gpt-6.3-astra"},
        {"type": "turn.started", "turn_id": "u-ok"},
        {"type": "item.completed", "turn_id": "u-ok", "item": {"type": "reasoning", "text": "thinking"}},
        {"type": "item.completed", "turn_id": "u-ok", "item": {"type": "agent_message", "role": "assistant", "status": "completed", "text": "bound reply"}},
        {"type": "turn.completed", "turn_id": "u-ok", "status": "completed"},
    )) + "\n"
    assert protocol.parse_codex_output(codex_stream, out_file, "gpt-6.3-astra") == ("bound reply", "t-ok", "gpt-6.3-astra", True)

    # Codex symlink, named pipe (FIFO, non-blocking), and invalid UTF-8 output files are rejected
    sym = tmp_path / "sym.txt"
    sym.symlink_to(out_file)
    with pytest.raises(protocol.ProviderProtocolError):
        protocol.parse_codex_output(codex_stream, sym, "gpt-6.3-astra")
    fifo = tmp_path / "out.fifo"
    os.mkfifo(fifo)
    t_fifo = time.monotonic()
    with pytest.raises(protocol.ProviderProtocolError, match="not a regular file"):
        protocol.parse_codex_output(codex_stream, fifo, "gpt-6.3-astra")
    assert time.monotonic() - t_fifo < 2.0
    bad_utf8 = tmp_path / "bad.txt"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(protocol.ProviderProtocolError, match="UTF-8"):
        protocol.parse_codex_output(codex_stream, bad_utf8, "gpt-6.3-astra")

    # Gemini healthy control with `response` field and authoritative assistant model
    agy_stream = json.dumps({"type": "result", "status": "SUCCESS", "conversation_id": "c-ok", "model": "gemini-4-neon-high", "response": "resp"}) + "\n"
    assert protocol.parse_agy_output(agy_stream, "gemini-4-neon-high") == ("resp", "c-ok", "gemini-4-neon-high", True)
    agy_asst = (
        json.dumps({"type": "status", "conversation_id": "c-ok", "status": "RUNNING", "message": "working"}) + "\n"
        + json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "model": "gemini-4-neon-high"}}) + "\n"
        + json.dumps({"type": "result", "status": "SUCCESS", "conversation_id": "c-ok", "result": "done"}) + "\n"
    )
    assert protocol.parse_agy_output(agy_asst, "gemini-4-neon-high") == ("done", "c-ok", "gemini-4-neon-high", True)

    # Combined stdout + stderr budget triggers overflow
    repo = make_clean_project(tmp_path)
    log_path = tmp_path / "cap.ndjson"
    exe = make_double(tmp_path, "claude", log_path, {"mode": "overflow", "bytes": 2500, "stderr_bytes": 2500})
    res = council.ask_council("Cap brief.", repo, ["claude"], approved_privacy(repo, gemini_approved=False), executables={"claude": exe}, max_output_bytes=4096)
    assert res["status"] == "error" and "exceeded limit" in res["results"]["claude"]["error"]


def test_agy_nested_message_envelope_validation_and_repeated_guests_cli(tmp_path: Path) -> None:
    import protocol

    res_ev = json.dumps({"type": "result", "status": "SUCCESS", "conversation_id": "c-ok", "result": "done"})
    bad_streams = [
        # Nested message with conflicting conversation_id / conversationId / session_id
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "conversation_id": "c-other", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "conversationId": "c-other", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "session_id": "c-other", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        # Nested message with error indicators
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "is_error": True, "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "error": "failed", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "errors": ["bad"], "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        # Nested message with disallowed or non-terminal status supplying the only model
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "status": "FAILED", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        json.dumps({"type": "assistant", "conversation_id": "c-ok", "status": "COMPLETED", "message": {"role": "assistant", "status": "IN_PROGRESS", "model": "gemini-4-neon-high"}}) + "\n" + res_ev + "\n",
        # Nested message on result with disallowed subtype
        json.dumps({"type": "result", "status": "SUCCESS", "conversation_id": "c-ok", "result": "done", "message": {"role": "assistant", "subtype": "error", "model": "gemini-4-neon-high"}}) + "\n",
    ]
    for stream in bad_streams:
        with pytest.raises(protocol.ProviderProtocolError):
            protocol.parse_agy_output(stream, "gemini-4-neon-high")

    # Repeated --guests options must accumulate (not silently discard earlier selections) and catch duplicates
    repo = make_clean_project(tmp_path, "cli-guests-repo")
    rc_dup = council.main(["--guests", "claude", "--guests", "claude", "--brief", "Hi", "--repo-root", str(repo)])
    assert rc_dup == 2
    ap = council._build_arg_parser()
    parsed = ap.parse_args(["--guests", "claude", "--guests", "codex,gemini"])
    assert council.parse_guest_names(list(parsed.raw_guests)) == ["claude", "codex", "gemini"]
    mixed = ap.parse_args(["--guests", "gemini", "--guest", "claude", "--guests", "codex"])
    assert council.parse_guest_names(list(mixed.raw_guests)) == ["gemini", "claude", "codex"]


def test_review_round_protocol_provenance_and_undrained_stream_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import proc_runner
    import protocol

    # 1. Claude contradictory status on outer result or nested message is rejected
    bad_claude = [
        {"type": "result", "subtype": "success", "status": "failed", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}, "message": {"role": "assistant", "status": "failed"}},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "s1", "result": "ok", "modelUsage": {"claude-opus-5-5": {}}, "message": {"role": "assistant", "error": "boom"}},
    ]
    for payload in bad_claude:
        with pytest.raises(protocol.ProviderProtocolError):
            protocol.parse_claude_output(json.dumps(payload), "opus")

    # 2. Codex earlier completed message cannot verify a different final reply, and item.started model conflicts fail closed
    out_file = tmp_path / "codex_second.txt"
    out_file.write_text("second", encoding="utf-8")
    earlier_verifies_later = "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "T"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "model": "gpt-6.3-astra", "text": "first"}},
        {"type": "item.completed", "item": {"id": "b", "type": "agent_message", "text": "second"}},
        {"type": "turn.completed"},
    )) + "\n"
    with pytest.raises(protocol.ProviderProtocolError):
        protocol.parse_codex_output(earlier_verifies_later, out_file, "gpt-6.3-astra")

    conflicting_started = "\n".join(json.dumps(e) for e in (
        {"type": "thread.started", "thread_id": "T"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "model": "gpt-6.3-astra", "text": "first"}},
        {"type": "item.started", "item": {"id": "b", "type": "agent_message", "model": "gpt-6.2-sol"}},
        {"type": "item.completed", "item": {"id": "b", "type": "agent_message", "text": "second"}},
        {"type": "turn.completed"},
    )) + "\n"
    with pytest.raises(protocol.ProviderProtocolError):
        protocol.parse_codex_output(conflicting_started, out_file, "gpt-6.3-astra")

    # 3. Gemini unbound assistant event cannot verify result model or pass with conflicting model
    unbound_agy = "\n".join(json.dumps(e) for e in (
        {"type": "assistant", "model": "gemini-4-neon-high", "text": "first answer"},
        {"type": "result", "status": "SUCCESS", "conversation_id": "B", "result": "other answer"},
    )) + "\n"
    with pytest.raises(protocol.ProviderProtocolError):
        protocol.parse_agy_output(unbound_agy, "gemini-4-neon-high")

    conflicting_unbound_agy = "\n".join(json.dumps(e) for e in (
        {"type": "assistant", "model": "gemini-4-neon-low", "text": "first answer"},
        {"type": "result", "status": "SUCCESS", "conversation_id": "B", "model": "gemini-4-neon-high", "result": "other answer"},
    )) + "\n"
    with pytest.raises(protocol.ProviderProtocolError):
        protocol.parse_agy_output(conflicting_unbound_agy, "gemini-4-neon-high")

    # 4. Incomplete subprocess stream draining fails closed instead of decoding partial chunks
    orig_thread = proc_runner.threading.Thread

    class _StuckStdoutThread(orig_thread):
        def is_alive(self) -> bool:
            return True if self.name == "stdout" else super().is_alive()

    monkeypatch.setattr(proc_runner.threading, "Thread", _StuckStdoutThread)
    with pytest.raises(proc_runner.ProviderProtocolError, match="did not finish draining"):
        proc_runner.run_isolated_process(
            [sys.executable, "-c", "print('ok')"],
            stdin_text="", cwd=tmp_path, timeout_s=5, max_output_bytes=4096,
        )


