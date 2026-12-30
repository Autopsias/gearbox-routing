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


def test_antigravity_counts_only_visible_results_and_orca_sessions(tmp_path, src, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex"))
    monkeypatch.setenv("ANTIGRAVITY_HOME", str(tmp_path / "agy"))
    monkeypatch.setenv("ORCA_AGY_SESSIONS_DIR", str(tmp_path / "orca-agy"))

    log = tmp_path / "orca-agy" / "sess-abc" / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
    log.parent.mkdir(parents=True)

    def row(kind, at="2026-12-13T00:40:00Z", **fields):
        return json.dumps({"type": kind, "created_at": at, **fields})

    records = [
        row("USER_INPUT", content=LINES[0]),
        row("GENERIC", content=LINES[1]),
        row("PLANNER_RESPONSE", thinking=LINES[2], content=LINES[2], tool_calls=[{"args": LINES[2]}]),
        row("SYSTEM_MESSAGE", at="2026-12-13T01:00:00Z", content=LINES[2]),
    ]
    log.write_text("\n".join(records))
    assert rc.main([str(src), "--session", "conv-1", "--until", "2026-12-13T00:50:00Z"]) == 1
    assert "2/3" in capsys.readouterr().out
    assert rc.main([str(src), "--session", "conv-1"]) == 0
    assert "3/3" in capsys.readouterr().out


def test_truncated_saved_source_fails_even_when_all_lines_were_shown(run, src):
    marker = "[Showing characters 0 to 13000. Call web_fetch_exa with this URL and offset=13000 to read more.]"
    body = "\n".join(LINES + [marker])
    (src / "a.txt").write_text(body, encoding="utf-8")
    code, out = run(record("user", body))
    assert code == 1 and "TRUNC" in out and "0 of 1 text files read" in out


def test_antigravity_infers_session_from_brain_scratch_path(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex"))
    monkeypatch.setenv("ANTIGRAVITY_HOME", str(tmp_path / "agy"))
    sid = "821ea88c-c1a7-484a-a6d6-ec61986cf06c"
    brain = tmp_path / "agy" / "brain" / sid
    src_file = brain / "scratch" / "source.md"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("\n".join(LINES), encoding="utf-8")
    log = brain / ".system_generated" / "logs" / "transcript_full.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"type": "GENERIC", "created_at": "2026-12-15T00:00:00Z", "content": "\n".join(LINES)}))
    assert rc.main([str(src_file)]) == 0
    assert "1 of 1 text files read" in capsys.readouterr().out


def _codex_env(tmp_path, monkeypatch, session_id):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    log = tmp_path / "codex" / "sessions/2026/12/20" / f"rollout-2026-12-20T10-00-00-{session_id}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    return log


def _codex_msg(role, blocks, at="2026-12-20T10:00:00Z"):
    rec = {"type": "response_item", "payload": {"type": "message", "role": role, "content": blocks}}
    if at is not None:
        rec["timestamp"] = at
    return json.dumps(rec)


def test_codex_counts_direct_user_paste_and_excludes_non_user_inputs(tmp_path, monkeypatch, capsys):
    log = _codex_env(tmp_path, monkeypatch, "codex-paste-1")
    pos_lines = [
        "direct user paste block one line",
        "direct user paste block two line",
        "repeated user paste line in log",
        "function call output visible line",
        "custom tool output visible line",
    ]
    src = tmp_path / "paste_src.txt"
    src.write_text("\n".join(pos_lines), encoding="utf-8")

    records = [
        '["not a dict record"]',
        "null",
        json.dumps({"type": "response_item", "timestamp": "2026-12-20T10:00:00Z", "payload": "malformed"}),
        _codex_msg(
            "user",
            [
                {"type": "input_text", "text": pos_lines[0]},
                {"type": "input_text", "text": pos_lines[1]},
                {"type": "input_text", "text": 12345},
                "raw-string-block",
            ],
            at="2026-12-20T10:00:00Z",
        ),
        _codex_msg(
            "user",
            [{"type": "input_text", "text": pos_lines[2] + "\n" + pos_lines[2]}],
            at="2026-12-20T10:01:00Z",
        ),
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-20T10:02:00Z",
            "payload": {"type": "function_call_output", "output": pos_lines[3]},
        }),
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-20T10:03:00Z",
            "payload": {"type": "custom_tool_call_output", "output": [{"type": "input_text", "text": pos_lines[4]}]},
        }),
    ]
    log.write_text("\n".join(records), encoding="utf-8")

    code = rc.main([str(src), "--session", "codex-paste-1", "--until", "2026-12-20T10:05:00Z"])
    out = capsys.readouterr().out
    assert code == 0
    assert "read      5/5" in out
    assert "1 of 1 text files read" in out

    # Truncated source must still fail even when every eligible line is visible.
    marker = "[Showing characters 0 to 13000. Call web_fetch_exa with this URL and offset=13000 to read more.]"
    trunc_src = tmp_path / "trunc_src.txt"
    trunc_src.write_text("\n".join(pos_lines + [marker]), encoding="utf-8")
    log.write_text("\n".join(records + [_codex_msg("user", [{"type": "input_text", "text": marker}])]), encoding="utf-8")
    code = rc.main([str(trunc_src), "--session", "codex-paste-1", "--until", "2026-12-20T10:05:00Z"])
    out = capsys.readouterr().out
    assert code == 1
    assert "TRUNC     6/6" in out
    assert "0 of 1 text files read" in out


def test_codex_excludes_non_user_inputs_and_undated_paste_with_cutoff(tmp_path, monkeypatch, capsys):
    log = _codex_env(tmp_path, monkeypatch, "codex-neg-1")
    neg_cases = [
        ("assistant message", _codex_msg("assistant", [{"type": "input_text", "text": "negative assistant message line"}])),
        ("developer message", _codex_msg("developer", [{"type": "input_text", "text": "negative developer message line"}])),
        ("image block", _codex_msg("user", [{"type": "input_image", "image_url": "negative image url metadata line"}])),
        ("output_text block", _codex_msg("user", [{"type": "output_text", "text": "negative output text block line"}])),
        ("string content", _codex_msg("user", "negative string content payload")),
        (
            "function_call arguments",
            json.dumps({
                "type": "response_item",
                "timestamp": "2026-12-20T10:00:00Z",
                "payload": {"type": "function_call", "arguments": "negative function call args line"},
            }),
        ),
        ("missing timestamp with cutoff", _codex_msg("user", [{"type": "input_text", "text": "negative missing timestamp line"}], at=None)),
        ("bad timestamp with cutoff", _codex_msg("user", [{"type": "input_text", "text": "negative invalid timestamp line"}], at="not-a-utc-time")),
        ("naive timestamp with cutoff", _codex_msg("user", [{"type": "input_text", "text": "negative naive timestamp line"}], at="2026-12-20T10:00:00")),
        ("invalid offset with cutoff", _codex_msg("user", [{"type": "input_text", "text": "negative invalid offset line"}], at="2026-12-20T10:00:00+25:00")),
        ("trailing newline timestamp", _codex_msg("user", [{"type": "input_text", "text": "negative trailing newline line"}], at="2026-12-20T10:00:00Z\n")),
        ("overlong fractional seconds", _codex_msg("user", [{"type": "input_text", "text": "negative overlong frac secs line"}], at="2026-12-20T10:00:00." + "0" * 5000 + "Z")),
        ("overlong offset fraction", _codex_msg("user", [{"type": "input_text", "text": "negative overlong offset frac line"}], at="2026-12-20T10:00:00+00:00:00." + "0" * 5000)),
    ]
    neg_texts = [
        "negative assistant message line",
        "negative developer message line",
        "negative image url metadata line",
        "negative output text block line",
        "negative string content payload",
        "negative function call args line",
        "negative missing timestamp line",
        "negative invalid timestamp line",
        "negative naive timestamp line",
        "negative invalid offset line",
        "negative trailing newline line",
        "negative overlong frac secs line",
        "negative overlong offset frac line",
    ]
    for (label, neg_rec), neg_line in zip(neg_cases, neg_texts):
        neg_src = tmp_path / f"neg_{label.replace(' ', '_')}.txt"
        neg_src.write_text(neg_line, encoding="utf-8")
        log.write_text(neg_rec, encoding="utf-8")
        code = rc.main([str(neg_src), "--session", "codex-neg-1", "--until", "2026-12-20T10:05:00Z"])
        out = capsys.readouterr().out
        assert code == 1, f"{label} should not count"
        assert "UNREAD    0/1" in out, f"{label} output: {out}"

    # Without a cutoff, user input without a timestamp still counts.
    no_ts_src = tmp_path / "no_ts_src.txt"
    no_ts_src.write_text("user paste without timestamp line", encoding="utf-8")
    log.write_text(_codex_msg("user", [{"type": "input_text", "text": "user paste without timestamp line"}], at=None), encoding="utf-8")
    code = rc.main([str(no_ts_src), "--session", "codex-neg-1"])
    out = capsys.readouterr().out
    assert code == 0 and "read      1/1" in out


def test_codex_until_mixed_precision(tmp_path, monkeypatch, capsys):
    log = _codex_env(tmp_path, monkeypatch, "codex-time-1")
    lines = [
        "earlier user message before cutoff",
        "exact whole second user message line",
        "exact zero millis user message line",
        "exact hour offset user message line",
        "exact frac offset user message line",
        "earlier tool result before cutoff",
        "exact zero millis tool result line",
        "later sub-microsecond user message line",
        "later hour-only utc offset message line",
        "later hour-only minus offset message line",
        "later frac offset user message line",
        "later half second user message line",
        "later half second tool result line",
    ]
    src = tmp_path / "timed_src.txt"
    src.write_text("\n".join(lines), encoding="utf-8")

    records = [
        _codex_msg("user", [{"type": "input_text", "text": lines[0]}], at="2026-12-20T09:59:59.999Z"),
        _codex_msg("user", [{"type": "input_text", "text": lines[1]}], at="2026-12-20T10:00:00Z"),
        _codex_msg("user", [{"type": "input_text", "text": lines[2]}], at="2026-12-20T10:00:00.000Z"),
        _codex_msg("user", [{"type": "input_text", "text": lines[3]}], at="2026-12-20T05:00:00.000-05"),
        _codex_msg("user", [{"type": "input_text", "text": lines[4]}], at="2026-12-20T10:00:00.5+00:00:00.5"),
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-20T09:59:59Z",
            "payload": {"type": "function_call_output", "output": lines[5]},
        }),
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-20T10:00:00.000Z",
            "payload": {"type": "custom_tool_call_output", "output": [{"type": "input_text", "text": lines[6]}]},
        }),
        _codex_msg("user", [{"type": "input_text", "text": lines[7]}], at="2026-12-20T10:00:00.0000005Z"),
        _codex_msg("user", [{"type": "input_text", "text": lines[8]}], at="2026-12-20T10:00:00.5+00"),
        _codex_msg("user", [{"type": "input_text", "text": lines[9]}], at="2026-12-20T05:00:00.5-05"),
        _codex_msg("user", [{"type": "input_text", "text": lines[10]}], at="2026-12-20T10:00:00-00:00:00.5"),
        _codex_msg("user", [{"type": "input_text", "text": lines[11]}], at="2026-12-20T10:00:00.500Z"),
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-20T10:00:00.500Z",
            "payload": {"type": "function_call_output", "output": lines[12]},
        }),
    ]
    log.write_text("\n".join(records), encoding="utf-8")

    for cutoff in ("2026-12-20T10:00:00Z", "2026-12-20T10:00:00.000Z", "2026-12-20T10:00:00+00"):
        code = rc.main([str(src), "--session", "codex-time-1", "--until", cutoff])
        out = capsys.readouterr().out
        assert code == 1
        assert "UNREAD    7/13" in out

    code = rc.main([str(src), "--session", "codex-time-1"])
    out = capsys.readouterr().out
    assert code == 0
    assert "read     13/13" in out


def test_until_fails_closed_for_tool_results_and_other_clients(tmp_path, monkeypatch, capsys):
    log = _codex_env(tmp_path, monkeypatch, "codex-closed-1")
    cutoff = "2026-12-20T10:00:00Z"

    def tool_rec(kind, text, at):
        payload = (
            {"type": kind, "output": text}
            if kind == "function_call_output"
            else {"type": kind, "output": [{"type": "input_text", "text": text}]}
        )
        rec = {"type": "response_item", "payload": payload}
        if at is not None:
            rec["timestamp"] = at
        return json.dumps(rec)

    bypass_cases = [
        ("overlong frac after cutoff", tool_rec("function_call_output", "tool output overlong fraction line", "2026-12-20T10:00:00." + "0" * 18 + "1Z")),
        ("huge frac after cutoff", tool_rec("function_call_output", "tool output huge fraction line", "2026-12-20T10:00:00." + "0" * 5000 + "1Z")),
        ("overlong offset frac", tool_rec("custom_tool_call_output", "custom output overlong offset line", "2026-12-20T05:00:00-05:00:00." + "0" * 18 + "1")),
        ("missing timestamp", tool_rec("function_call_output", "tool output missing timestamp line", None)),
        ("naive timestamp", tool_rec("custom_tool_call_output", "custom output naive timestamp line", "2026-12-20T09:00:00")),
        ("invalid offset", tool_rec("function_call_output", "tool output invalid offset line", "2026-12-20T10:00:00+25:00")),
        ("claude overlong frac", record("user", "claude user overlong fraction line", at="2026-12-20T10:00:00." + "0" * 18 + "1Z")),
        ("antigravity overlong frac", json.dumps({"type": "GENERIC", "created_at": "2026-12-20T10:00:00." + "0" * 18 + "1Z", "content": "antigravity overlong fraction line"})),
    ]
    texts = [
        "tool output overlong fraction line",
        "tool output huge fraction line",
        "custom output overlong offset line",
        "tool output missing timestamp line",
        "custom output naive timestamp line",
        "tool output invalid offset line",
        "claude user overlong fraction line",
        "antigravity overlong fraction line",
    ]
    for (label, raw_rec), line in zip(bypass_cases, texts):
        src = tmp_path / f"closed_{label.replace(' ', '_')}.txt"
        src.write_text(line, encoding="utf-8")
        log.write_text(raw_rec, encoding="utf-8")
        code = rc.main([str(src), "--session", "codex-closed-1", "--until", cutoff])
        out = capsys.readouterr().out
        assert code == 1, f"{label} bypassed --until"
        assert "UNREAD    0/1" in out, f"{label} output: {out}"

    valid_src = tmp_path / "valid_src.txt"
    valid_src.write_text("valid tool result before cutoff line", encoding="utf-8")
    log.write_text(tool_rec("function_call_output", "valid tool result before cutoff line", "2026-12-20T09:59:59Z"), encoding="utf-8")
    assert rc.shown(log, until="not-a-utc-time") == ""
    for bad_until in ("not-a-utc-time", "2026-12-20T10:00:00", "2026-12-20T10:00:00." + "0" * 19 + "Z"):
        with pytest.raises(SystemExit, match="invalid --until"):
            rc.main([str(valid_src), "--session", "codex-closed-1", "--until", bad_until])


def test_annotated_youtube_frame_markers_do_not_cause_false_unread(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    log = tmp_path / "home" / "projects" / "p" / "yt1.jsonl"
    log.parent.mkdir(parents=True)
    src = tmp_path / "source.md"
    raw_lines = [
        "Title: Sample Talk on Harness Design",
        "[00:00] Opening caption line from the video",
        "> FRAME [00:00] frames/t00000.jpg | on screen: (not read yet)",
        "[01:15] Closing caption line from the video",
        "> FRAME [01:15] frames/t00075.jpg | on screen: (not read yet)",
    ]
    # Session read source.md once while markers still said (not read yet), then edited markers in place.
    log.write_text(record("user", "\n".join(raw_lines)), encoding="utf-8")
    annotated = [
        raw_lines[0],
        raw_lines[1],
        "> FRAME [00:00] frames/t00000.jpg | on screen: speaker at whiteboard",
        raw_lines[3],
        "> FRAME [01:15] frames/t00075.jpg | on screen: slide with 3 boxes",
    ]
    src.write_text("\n".join(annotated), encoding="utf-8")
    code = rc.main([str(src), "--session", "yt1"])
    out = capsys.readouterr().out
    assert code == 0 and "read      3/3" in out

    # Negative control 1: unread source still fails 0/3 even when frames are annotated.
    log.write_text(record("user", "unrelated tool output"), encoding="utf-8")
    code = rc.main([str(src), "--session", "yt1"])
    out = capsys.readouterr().out
    assert code == 1 and "UNREAD    0/3" in out

    # Negative control 2: an unannotated `(not read yet)` marker is NOT skipped.
    mixed = annotated[:4] + [raw_lines[4]]
    src.write_text("\n".join(mixed), encoding="utf-8")
    code = rc.main([str(src), "--session", "yt1"])
    out = capsys.readouterr().out
    assert code == 1 and "UNREAD    0/4" in out
