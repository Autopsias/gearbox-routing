"""read_coverage.py against a small session log: what the model saw counts, and nothing else."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import read_coverage as rc  # noqa: E402

LINES = ["first line of the file <a>", 'second line says "hello" to you', "third line closes the file"]


def record(kind, body, at="2026-01-01T10:00:00Z", **extra):
    key = {"user": {"message": {"content": [{"type": "tool_result", "content": body}]}},
           "attachment": {"attachment": {"prompt": body}},
           "assistant": {"message": {"content": [{"type": "text", "text": body}]}}}[kind]
    return json.dumps({"type": kind, "timestamp": at, **key, **extra})


@pytest.fixture
def src(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("\n".join(LINES), encoding="utf-8")
    return tmp_path / "src"


@pytest.fixture
def run(tmp_path, src, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    log = tmp_path / "home" / "projects" / "p" / "s1.jsonl"
    log.parent.mkdir(parents=True)

    def go(*records, args=()):
        log.write_bytes("\n".join(records).encode() + b'\n{"bad": "\xff"}\n{half a rec')
        code = rc.main([str(src), "--session", "s1", *args])
        return code, capsys.readouterr().out
    return go


def test_a_result_that_lost_its_middle_is_unread_and_a_full_one_is_read(run):
    code, out = run(record("user", LINES[0] + "\n... [900 chars elided] ...\n" + LINES[2]))
    assert code == 1 and "UNREAD    2/3" in out
    code, out = run(record("user", "\n".join(LINES)))
    assert code == 0 and "1 of 1 text files read" in out


def test_escaped_repl_output_and_attachments_count(run):
    escaped = LINES[0].replace("<", "&lt;").replace(">", "&gt;") + "\\n" + LINES[1].replace('"', '\\"')
    assert run(record("user", escaped), record("attachment", LINES[2]))[0] == 0


def test_agent_text_and_the_uncut_copy_do_not_count(run):
    whole = "\n".join(LINES)
    code, out = run(record("assistant", whole), record("user", "cut", toolUseResult={"stdout": whole}))
    assert code == 1 and "0/3" in out


def test_until_ignores_what_came_later(run):
    late = record("user", "\n".join(LINES), at="2026-01-02T10:00:00Z")
    assert run(late, args=["--until", "2026-01-01T12:00:00Z"])[0] == 1
    assert run(late)[0] == 0


def test_a_notebook_counts_by_cell_lines_and_dot_files_are_never_opened(run, src):
    (src / "n.ipynb").write_text(json.dumps({"cells": [{"source": [ln + "\n" for ln in LINES]}]}), encoding="utf-8")
    (src / ".env.example").write_text("A_SECRET_NAME=never shown here", encoding="utf-8")
    (src / "pic.png").write_bytes(b"\x89PNG\xff\xfe")
    code, out = run(record("user", "\n".join(LINES)))
    assert code == 0 and "2 of 2 text files read; 1 not text" in out and ".env" not in out


def test_a_wrong_path_or_session_stops_with_the_reason(run, src, tmp_path):
    with pytest.raises(SystemExit, match="not found"):
        rc.main([str(tmp_path / "nope"), "--session", "s1"])
    with pytest.raises(SystemExit, match="no log for session"):
        rc.main([str(src), "--session", "other"])


def test_codex_counts_only_visible_results(tmp_path, src, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    log = tmp_path / "sessions/2026/12/12/rollout-2026-12-12T19-17-37-thread-1.jsonl"
    log.parent.mkdir(parents=True)

    def row(kind, output, at="2026-12-12T10:00:00Z"):
        return json.dumps({"type": "response_item", "timestamp": at, "payload": {"type": kind, "output": output}})

    records = [row("function_call_output", LINES[0]), row("custom_tool_call_output", [{"type": "input_text", "text": LINES[1]}, {"type": "input_image", "image_url": LINES[2]}]),
               row("message", LINES[2]), row("function_call", LINES[2]), row("function_call_output", LINES[2], "2026-12-12T12:00:00Z")]
    log.write_text("\n".join(records))
    assert rc.main([str(src), "--until", "2026-12-12T11:00:00Z"]) == 1
    assert "2/3" in capsys.readouterr().out
    assert rc.main([str(src), "--session", "thread-1"]) == 0
    assert "3/3" in capsys.readouterr().out
