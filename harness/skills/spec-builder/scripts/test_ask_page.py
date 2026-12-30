"""Regression tests for ask_page.py final rework findings 1-6."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ask_page  # noqa: E402

ASK_PAGE = HERE / "ask_page.py"


def _run_ask(*args: str, env: dict[str, str] | None = None, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ASK_PAGE), *args],
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
    )


def _new_session(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    env = dict(os.environ, GRILL_HOME=str(tmp_path / "grill_home"))
    r = _run_ask("new", "--topic", "Test topic", "--intent", "Check wrapper", env=env)
    assert r.returncode == 0, r.stderr
    session = Path(json.loads(r.stdout)["session"])
    return session, env


def _append_event(session: Path, seq: int, actions: list[dict]) -> None:
    ev = {"type": "send", "seq": seq, "at": "2026-12-06T12:00:00Z", "session": str(session), "actions": actions}
    with (session / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, separators=(",", ":")) + "\n")


def test_ask_page_wait_does_not_discard_unacked_send_when_skipping_later_dup(tmp_path):
    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    # Send 2 = valid unacked thread note; Send 3 = pure duplicate of Send 1
    _append_event(session, 2, [{"q": "q1", "type": "thread", "text": "Valid note"}])
    _append_event(session, 3, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    (session / "server.json").write_text(json.dumps({"pid": os.getpid(), "port": 1, "url": "http://127.0.0.1:1/"}), encoding="utf-8")

    r_wait = _run_ask("wait", "--session", str(session), "--after", "2", "--timeout", "0.2", env=env)
    assert r_wait.returncode == 3 and "REPEAT_SEND_SKIPPED seq=3" in r_wait.stderr, r_wait.stderr

    # Send 2 MUST still be delivered by pending; saved cursor must not have jumped past Send 2
    r_pend = _run_ask("pending", "--session", str(session), env=env)
    assert r_pend.returncode == 0, r_pend.stderr
    assert [json.loads(ln)["seq"] for ln in r_pend.stdout.strip().splitlines()] == [2]


def test_ask_page_pending_deduplicates_identical_unacked_sends_in_same_batch(tmp_path):
    session, env = _new_session(tmp_path)
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}, {"k": "B", "text": "No"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0

    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    _append_event(session, 2, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    _append_event(session, 3, [{"q": "q1", "type": "answer", "kind": "option", "option": "B"}])
    _append_event(session, 4, [{"q": "q1", "type": "answer", "kind": "option", "option": "B"}])

    r1 = _run_ask("pending", "--session", str(session), env=env)
    assert r1.returncode == 0
    assert "REPEAT_SEND_SKIPPED seq=2" in r1.stderr and "REPEAT_SEND_SKIPPED seq=4" in r1.stderr, r1.stderr
    assert [json.loads(ln)["seq"] for ln in r1.stdout.strip().splitlines()] == [1, 3]

    # Replay before ack still delivers only 1 and 3
    r2 = _run_ask("pending", "--session", str(session), env=env)
    assert r2.returncode == 0
    assert [json.loads(ln)["seq"] for ln in r2.stdout.strip().splitlines()] == [1, 3]


def test_ask_page_reopen_durable_boundary_blocks_late_ack_and_allows_post_reopen_send(tmp_path, monkeypatch):
    # Part A: late ack of pre-reopen send does not replay into handled_answers
    session, env = _new_session(tmp_path / "late_ack")
    seed = json.dumps({"questions": [
        {"id": "q1", "round": 1, "title": "Q1?", "options": [{"k": "A", "text": "Yes"}], "rec": {"option": "A", "why": "w"}},
    ]})
    assert _run_ask("patch", "--session", str(session), env=env, stdin=seed).returncode == 0
    _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"questions": [{"id": "q1", "status": "reopened", "answer": None}]})).returncode == 0
    # Late acknowledgement of pre-reopen seq 1
    assert _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0
    # Post-reopen Send 2 with same answer MUST be delivered
    _append_event(session, 2, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    r_late = _run_ask("pending", "--session", str(session), env=env)
    assert r_late.returncode == 0 and "REPEAT_SEND_SKIPPED" not in r_late.stderr
    assert [json.loads(ln)["seq"] for ln in r_late.stdout.strip().splitlines()] == [2]

    # Part B: post-reopen send arriving right after reopened state becomes visible is not dropped
    sess2, env2 = _new_session(tmp_path / "race")
    assert _run_ask("patch", "--session", str(sess2), env=env2, stdin=seed).returncode == 0
    _append_event(sess2, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
    assert _run_ask("patch", "--session", str(sess2), env=env2, stdin=json.dumps({"agent": {"handled": 1}})).returncode == 0

    real_run_node = ask_page._run_node

    def _run_node_with_concurrent_send(cmd_args, *, input_bytes=None, forward=True):
        rc = real_run_node(cmd_args, input_bytes=input_bytes, forward=forward)
        if rc == 0 and cmd_args and cmd_args[0] == "patch":
            _append_event(sess2, 2, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
        return rc

    patch_file = tmp_path / "race" / "reopen.json"
    patch_file.write_text(json.dumps({"questions": [{"id": "q1", "status": "reopened", "answer": None}]}), encoding="utf-8")
    monkeypatch.setattr(ask_page, "_run_node", _run_node_with_concurrent_send)
    assert ask_page._cmd_patch(argparse.Namespace(session=str(sess2), file=str(patch_file))) == 0

    r_race = _run_ask("pending", "--session", str(sess2), env=env2)
    assert r_race.returncode == 0 and "REPEAT_SEND_SKIPPED" not in r_race.stderr
    assert [json.loads(ln)["seq"] for ln in r_race.stdout.strip().splitlines()] == [2]


def test_ask_page_stop_refuses_prefix_sibling_session_path(tmp_path, monkeypatch):
    sess = tmp_path / "sess"
    other = tmp_path / "sess-other"
    sess.mkdir()
    other.mkdir()

    assert ask_page._cmd_matches_server(f"node {ask_page.SERVER_MJS} serve --session {other}", sess) is False
    assert ask_page._cmd_matches_server(f"node {ask_page.SERVER_MJS} serve --session={other}", sess) is False
    assert ask_page._cmd_matches_server(f"node {ask_page.SERVER_MJS} serve --session {sess}", sess) is True
    assert ask_page._cmd_matches_server(f"node {ask_page.SERVER_MJS} serve --session={sess}", sess) is True

    (sess / "server.json").write_text(json.dumps({"pid": 515151}), encoding="utf-8")
    killed: list[int] = []
    seen_ps: list[list[str]] = []
    monkeypatch.setattr(ask_page, "_pid_alive", lambda pid: True)
    def _fake_ps(cmd, *a, **kw):
        seen_ps.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=f"node {ask_page.SERVER_MJS} serve --session {other}\n", stderr="")
    monkeypatch.setattr(ask_page.subprocess, "run", _fake_ps)
    monkeypatch.setattr(ask_page.os, "kill", lambda pid, sig: killed.append(pid))
    rc = ask_page._cmd_stop(argparse.Namespace(session=str(sess)))
    assert rc == 1 and killed == []
    assert seen_ps == [["ps", "-ww", "-p", "515151", "-o", "args="]]


def test_ask_page_health_handles_out_of_range_pid_without_crashing(tmp_path):
    assert ask_page._pid_alive(2147483648) is False
    assert ask_page._pid_alive(0) is False
    assert ask_page._pid_alive(-1) is False

    session, env = _new_session(tmp_path)
    (session / "server.json").write_text(json.dumps({"pid": 2147483648, "port": 9999, "url": "http://127.0.0.1:9999/"}), encoding="utf-8")
    r = _run_ask("health", "--session", str(session), env=env)
    assert r.returncode == 1
    assert "OverflowError" not in r.stderr and "Traceback" not in r.stderr
    data = json.loads(r.stdout)
    assert data["ok"] is False and data["pid_alive"] is False and data["pid"] == 2147483648


def test_ask_page_patch_handles_malformed_saved_questions_non_list(tmp_path):
    session, env = _new_session(tmp_path)
    (session / "state.json").write_text(json.dumps({"questions": 1}), encoding="utf-8")
    bad = json.dumps({"cards": [], "topic": 42, "questions": [{"id": "q1"}]})
    r = _run_ask("patch", "--session", str(session), env=env, stdin=bad)
    assert r.returncode == 2
    assert "TypeError" not in r.stderr and "Traceback" not in r.stderr
    for needle in ("cards", "topic must be a string", "q1: new question requires"):
        assert needle in r.stderr, f"missing {needle!r} in:\n{r.stderr}"


def test_ask_page_pid_cmdline_accepts_argv_list_and_ps_fallback(tmp_path, monkeypatch):
    sess = tmp_path / "sess with space"
    sess.mkdir()
    assert ask_page._cmd_matches_server(["node", str(ask_page.SERVER_MJS), "serve", "--session", str(sess)], sess) is True
    assert ask_page._cmd_matches_server(["node", str(ask_page.SERVER_MJS), "serve", f"--session={tmp_path}"], sess) is False

    calls: list[list[str]] = []
    def _fake_ps(cmd, *a, **kw):
        calls.append(list(cmd))
        if "-ww" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="error: unsupported option (BSD syntax)\n")
        return subprocess.CompletedProcess(cmd, 0, stdout=f"node {ask_page.SERVER_MJS} serve --session {tmp_path}\n", stderr="")
    monkeypatch.setattr(ask_page.subprocess, "run", _fake_ps)
    got = ask_page._pid_cmdline(515152)
    assert got == f"node {ask_page.SERVER_MJS} serve --session {tmp_path}"
    assert calls == [["ps", "-ww", "-p", "515152", "-o", "args="], ["ps", "-p", "515152", "-o", "args="]]


def test_ask_page_wait_goes_on_when_the_machine_cannot_start_a_program(tmp_path, monkeypatch, capsys):
    session, _ = _new_session(tmp_path)
    (session / "server.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    calls = []

    def _no_process_then_a_send(cmd_args, *, input_bytes=None, forward=True):
        calls.append(cmd_args[0])
        if calls.count("wait") <= 2:
            raise BlockingIOError(35, "Resource temporarily unavailable")
        _append_event(session, 1, [{"q": "q1", "type": "answer", "kind": "accept", "option": "A"}])
        return 0

    monkeypatch.setattr(ask_page, "_run_node", _no_process_then_a_send)
    monkeypatch.setattr(ask_page.time, "sleep", lambda _s: calls.append("sleep"))
    assert ask_page.main(["wait", "--session", str(session), "--after", "0", "--timeout", "30"]) == 0
    assert calls == ["wait", "sleep", "wait", "sleep", "wait"]
    assert json.loads(capsys.readouterr().out)["seq"] == 1
