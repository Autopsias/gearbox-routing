import json
import subprocess

import pytest

import run_state_io as rsi
import second_orchestrator as so

TERM = {"connected": True, "agentIdentity": "claude", "title": "Plan tab", "worktreePath": "/w/ribbon"}


@pytest.fixture
def plan(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_owner")
    rsi.record_batch(tmp_path, ["s44"], "DISPATCHED")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "intruder")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_intruder")
    return tmp_path


def _orca(monkeypatch, payload):
    monkeypatch.setattr(so.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=payload))


def test_refuses_while_the_owner_terminal_is_open(plan, monkeypatch):
    _orca(monkeypatch, json.dumps({"result": {"terminal": TERM}}))
    why = so.refusal(plan, {"s44": "DOING"})
    assert "/w/ribbon" in why and "Plan tab" in why
    assert so.refusal(plan, {"s44": "DOING"}, take_over=True) is None


@pytest.mark.parametrize("payload", ["", '{"ok": false}', json.dumps({"result": {"terminal": {}}})])
def test_allows_when_the_owner_terminal_is_gone(plan, monkeypatch, payload):
    _orca(monkeypatch, payload)
    assert so.refusal(plan, {"s44": "DOING"}) is None


def test_allows_the_owner_and_a_finished_batch(plan, monkeypatch):
    _orca(monkeypatch, json.dumps({"result": {"terminal": TERM}}))
    assert so.refusal(plan, {"s44": "DONE"}) is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner")
    assert so.refusal(plan, {"s44": "DOING"}) is None
