#!/usr/bin/env python3
"""record_batch names the orchestrator's Orca terminal, so a peer session can
message a non-Claude orchestrator (its CLAUDE_CODE_SESSION_ID is absent).

Run: pytest skills/plan-execute/scripts/test_record_batch_orchestrator.py -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_state_io as rsi  # noqa: E402


def test_record_batch_keeps_orca_terminal(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_abc")
    rsi.record_batch(tmp_path, ["s01"], "DISPATCHED")
    lb = rsi.load_state(tmp_path)["last_batch"]
    assert lb["orchestrator_terminal"] == "term_abc"
    assert lb["orchestrator_session_id"] is None


def test_record_batch_without_orca_records_none(tmp_path, monkeypatch):
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    rsi.record_batch(tmp_path, ["s01"], "DISPATCHED")
    assert rsi.load_state(tmp_path)["last_batch"]["orchestrator_terminal"] is None


def test_nested_clients_record_the_orchestrator_not_the_parent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("CODEX_THREAD_ID", "inner")
    for harness, expected in (("codex", "inner"), ("claude", "outer")):
        rsi.record_batch(tmp_path, ["s01"], "DISPATCHED", harness=harness)
        batch = rsi.load_state(tmp_path)["last_batch"]
        assert batch["orchestrator_session_id"] == expected
        assert batch["orchestrator_client"] == harness
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    rsi.record_batch(tmp_path, ["s01"], "DISPATCHED")
    assert rsi.load_state(tmp_path)["last_batch"]["orchestrator_session_id"] == "inner"
