"""Tests for scripts/run_board/present.py and Today.open path handling."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import present as pr  # noqa: E402
import today as td  # noqa: E402


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%H:%M")


def _write_transcript(tmp_path, name, records):
    path = tmp_path / f"{name}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _asst(epoch, text, session="s1"):
    return {
        "type": "assistant",
        "sessionId": session,
        "timestamp": _iso(epoch),
        "message": {"content": [{"type": "text", "text": text}]},
    }


def _human(epoch, text, session="s1"):
    return {
        "type": "user",
        "sessionId": session,
        "timestamp": _iso(epoch),
        "origin": {"kind": "human"},
        "message": {"content": [{"type": "text", "text": text}]},
    }


def _box_answer(epoch, question, options, answer, session="s1"):
    return {
        "type": "user",
        "sessionId": session,
        "timestamp": _iso(epoch),
        "toolUseResult": {
            "questions": [{"question": question, "options": options}],
            "answers": {question: answer},
        },
        "message": {"content": []},
    }


# ---- Seven required tests for the right question (_evidence/s01/question.txt) ----


def test_q1_later_free_text_does_not_hide_recent_answer(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q1", [
        _asst(t0, "**Decision A: merge target**\n- **A1:** Merge into main now\n- **A2:** Wait until tomorrow"),
        _human(t0 + 60, "A1"),
        _asst(t0 + 120, "Done. The branch is merged."),
        _human(t0 + 3600, "thanks, check the logs"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "Before that," in line
    assert "A1" in line
    assert "Merge into main now" in line
    assert "it answered" not in line


def test_q2_own_words_behind_letter_replace_option_words(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q2", [
        _asst(t0, "**Decision A: cleanup list**\n- **A1:** Keep everything\n- **A3:** Delete the default folders"),
        _human(t0 + 60, "A3: keep alpha and remove beta only"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "A3: keep alpha and remove beta only" in line
    assert "Delete the default folders" not in line
    assert "it answered" not in line


def test_q3_yes_after_question_without_needs_you_after_older_decision(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q3", [
        _asst(t0, "**Decision A: old choice**\n- **A1:** Old option one\n- **A2:** Old option two\nNeeds you: A1 or A2."),
        _human(t0 + 60, "A1"),
        _asst(t0 + 120, "Should I also restart the local preview server?"),
        _human(t0 + 180, "yes"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "Should I also restart the local preview server?" in line
    assert 'the tab had just written:' in line
    assert "it answered" not in line


def test_q4_question_box_with_long_options(tmp_path):
    t0 = 1_767_000_000
    long_opts = [
        {"label": f"Option {i}", "description": "Very long option description " * 20}
        for i in range(1, 5)
    ]
    path = _write_transcript(tmp_path, "q4", [
        _box_answer(t0 + 60, "Which deployment window fits best?", long_opts, "Option 2"),
    ])
    got = pr.typed({"session": "s1", "path": path})
    assert got == (t0 + 60, "Option 2", "Which deployment window fits best?")
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert 'the question of the box: "Which deployment window fits best?"' in line
    assert "Very long option description" not in line
    assert "it answered" not in line


def test_q5_second_text_after_same_message(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q5", [
        _asst(t0, "**Decision B: retry limit**\n- **B1:** Three retries\n- **B2:** Five retries"),
        _human(t0 + 60, "B1"),
        _human(t0 + 90, "also ping me when ready"),
    ])
    got = pr.typed({"session": "s1", "path": path})
    assert got == (t0 + 90, "also ping me when ready", None)
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "a later word, to no new question" in line
    assert "Before that," in line
    assert "Three retries" in line
    assert "it answered" not in line


def test_q6_answer_inside_pasted_content_wrapper(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q6", [
        _asst(t0, "**Decision C: format**\n- **C1:** Plain text\n- **C2:** Compact JSON"),
        _human(t0 + 60, '<pasted_content id="1">C2</pasted_content>'),
    ])
    got = pr.typed({"session": "s1", "path": path})
    assert got[1] == "C2"
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert '"C2"' in line
    assert "Compact JSON" in line
    assert "it answered" not in line


def test_q7_free_text_after_message_on_another_subject(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "q7", [
        _asst(t0, "The nightly backup finished with zero warnings."),
        _human(t0 + 60, "please open the billing draft next"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "the tab had just written:" in line
    assert "nightly backup finished" in line
    assert "it answered" not in line


# ---- Additional unit tests for typed, typed_line, twins, plan_rows, after_question, Today.open ----


def test_typed_skips_no_request_and_handles_missing_record(tmp_path):
    assert pr.typed({"session": "codex-1"}) is False
    assert pr.typed_line({"session": "codex-1"}, _clock) == "what was typed here is not known"

    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "skip", [
        _asst(t0, "Ready."),
        _human(t0 + 10, "You have 1 orchestration message from peer"),
        _human(t0 + 20, "/status"),
        _human(t0 + 30, "<command-name>/clear</command-name>"),
        _human(t0 + 40, "This session is being continued from a previous conversation"),
    ])
    assert pr.typed({"session": "s1", "path": path}) is None
    assert pr.typed_line({"session": "s1", "path": path}, _clock) == ""


def test_typed_line_length_cap_and_first_text(tmp_path):
    t0 = 1_767_000_000
    first_path = _write_transcript(tmp_path, "first", [_human(t0, "start the audit")])
    line = pr.typed_line({"session": "s1", "path": first_path}, _clock)
    assert "the first text of this tab" in line
    assert "the tab wrote nothing after it" in line

    long_title = "Decision A: " + ("long title word " * 12)
    long_opt = "detailed option text " * 15
    msg = "\n".join([
        f"**{long_title}**",
        f"- **A1:** {long_opt}",
        f"- **A2:** {long_opt}",
        f"- **A3:** {long_opt}",
        f"- **A4:** {long_opt}",
    ])
    cap_path = _write_transcript(tmp_path, "cap", [
        _asst(t0, msg),
        _human(t0 + 60, "A1, A2, A3, A4 " + ("extra " * 50)),
        _asst(t0 + 120, "Noted."),
    ])
    cap_line = pr.typed_line({"session": "s1", "path": cap_path}, _clock)
    assert len(cap_line) <= 1000
    assert "…" in cap_line
    assert "and 1 more" in cap_line
    assert "the tab wrote 1 message after it" in cap_line


def test_twins_and_plan_rows():
    t0 = 1_767_000_000
    tabs = [
        {"name": "alpha", "session": "s1"},
        {"name": "alpha", "session": "s2"},
        {"name": "beta", "session": "s3"},
    ]
    assert pr.twins(tabs) == {"alpha"}

    plans = [
        {"name": "Plan One", "shows": "works", "tab": "alpha", "now": "Running tests"},
        {"name": "Plan Two", "shows": "still", "still_since": t0, "tab": "beta", "now": "Waiting on review"},
        {"name": "Plan Three", "shows": "waits", "tab": None, "now": "Not started"},
    ]
    rows = pr.plan_rows(plans, tabs, _clock)
    assert len(rows) == 3
    assert "works" in rows[0] and "reaches neither tab" in rows[0]
    assert f"stands still since {_clock(t0)}" in rows[1] and 'tab "beta"' in rows[1]
    assert "waits" in rows[2] and "no open tab" in rows[2]


def test_after_question(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "aq", [
        _asst(t0, "**Decision A: ship?**\n- **A1:** Ship now\n- **A2:** Hold\nNeeds you: A1 or A2."),
        _human(t0 + 60, '<pasted_content id="1">I think we should check the staging logs first</pasted_content>'),
    ])
    tabs = [
        {"session": "s1", "path": path},
        {"session": "codex-1"},
    ]
    found = pr.after_question(tabs)
    assert found == [("s1", float(t0), float(t0 + 60))]


def test_today_open_has_path_and_facts_tabs_omits_it(tmp_path, monkeypatch):
    t0 = 1_767_000_000
    p = _write_transcript(tmp_path, "claude-tab", [_asst(t0, "Working on it.")])
    view = td.Today(
        home=tmp_path,
        picks=tmp_path / "picks.ndjson",
        ledger=tmp_path / "ledger.json",
        snapshot=tmp_path / "snap.json",
        deliver=lambda *a: False,
        agents=lambda: [{"session": "ag-1", "name": "ag", "status": "idle", "changed": t0, "said_at": t0, "cwd": "", "now": "Idle", "data": b""}],
        show=lambda *a: None,
    )
    monkeypatch.setattr(view, "open_tabs", lambda: [{
        "session": "c1", "name": "claude", "status": "idle", "path": p,
        "changed": t0, "cwd": "", "data": b"", "asks": b"", "said": "Working on it.",
        "prompt": "", "address": "uds:/tmp/x", "now": "Working on it.", "said_at": t0,
    }])
    monkeypatch.setattr(view, "find_plans", lambda tabs: {})
    view.read_tabs()

    by_session = {t["session"]: t for t in view.open}
    assert by_session["c1"]["path"] == p
    assert "path" not in by_session["ag-1"]
    assert len(view.facts["tabs"]) == 2
    assert ["path" in t for t in view.facts["tabs"]] == [False, False]


def test_typed_line_preserves_asterisks_and_backticks_in_typed_text(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "lit", [
        _asst(t0, "**Decision A: cleanup**\n- **A1:** Remove temp files\n- **A2:** Keep all"),
        _human(t0 + 60, "A1: run `rm -f *.tmp` only"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "`rm -f *.tmp`" in line


def test_repeated_identical_question_is_not_marked_later_word(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "repeat", [
        _asst(t0, "Continue to the next batch?"),
        _human(t0 + 60, "yes"),
        _asst(t0 + 120, "Continue to the next batch?"),
        _human(t0 + 180, "yes"),
    ])
    got = pr.typed({"session": "s1", "path": path})
    assert got == (t0 + 180, "yes", "Continue to the next batch?")
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "a later word, to no new question" not in line
    assert "Continue to the next batch?" in line


def test_duplicate_option_code_in_message_is_not_guessed_as_last_match(tmp_path):
    t0 = 1_767_000_000
    msg = "\n".join([
        "**First list**",
        "1. Keep the old cache",
        "2. Clear the old cache",
        "",
        "**Second list**",
        "1. Deploy to staging",
        "2. Deploy to production",
    ])
    path = _write_transcript(tmp_path, "dup-code", [
        _asst(t0, msg),
        _human(t0 + 60, "1"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "it names:" not in line
    assert "the tab had just written:" in line


def test_own_words_preserve_trailing_dot_and_shell_punctuation(tmp_path):
    t0 = 1_767_000_000
    path = _write_transcript(tmp_path, "lit-dot", [
        _asst(t0, "**Decision A: staging**\n- **A1:** Stage specific files\n- **A2:** Stage nothing"),
        _human(t0 + 60, "A1: run git add ."),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert 'it names: "A1: run git add ."' in line


def test_backtick_and_plain_duplicate_option_codes_are_not_guessed(tmp_path):
    t0 = 1_767_000_000
    msg = "\n".join([
        "**Decision 1: cache**",
        "- `A1`: Keep the cache",
        "- `A2`: Wipe the cache",
        "",
        "**Decision 2: deploy**",
        "- A1: Deploy to staging",
        "- A2: Deploy to production",
    ])
    path = _write_transcript(tmp_path, "dup-backtick", [
        _asst(t0, msg),
        _human(t0 + 60, "A1"),
    ])
    assert pr._chosen("A1", msg) == (["A1"], [])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "it names:" not in line
    assert "the tab had just written:" in line


def test_backtick_formatted_unique_option_matches_and_prose_does_not_duplicate(tmp_path):
    t0 = 1_767_000_000
    msg = "\n".join([
        "**Decision A: release mode**",
        "- `A1`: Ship canary build",
        "- `A2`: Ship full build",
        "",
        "A1-style builds took 1.5 minutes; `A1_test` passed.",
    ])
    path = _write_transcript(tmp_path, "bt-unique", [
        _asst(t0, msg),
        _human(t0 + 60, "A1"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "it names:" in line
    assert "Ship canary build" in line
    assert "Decision A: release mode" in line


def test_bold_span_covering_whole_option_label_matches(tmp_path):
    t0 = 1_767_000_000
    msg = "\n".join([
        "**Decision A: rollout**",
        "- **A1 (recommended):** Ship to staging first",
        "- **A2. Ship directly to prod**",
    ])
    path = _write_transcript(tmp_path, "bold-span", [
        _asst(t0, msg),
        _human(t0 + 60, "A1"),
    ])
    line = pr.typed_line({"session": "s1", "path": path}, _clock)
    assert "it names:" in line
    assert "Ship to staging first" in line
    assert "Decision A: rollout" in line


def test_numbered_and_bare_space_duplicate_option_codes_are_not_guessed(tmp_path):
    t0 = 1_767_000_000
    for first in ("1. A1: Keep cache", "A1 Keep cache"):
        msg = "\n".join([
            "**Decision 1: cache**",
            first,
            "",
            "**Decision 2: deploy**",
            "- A1: Deploy to production",
        ])
        assert pr._chosen("A1", msg) == (["A1"], [])
        path = _write_transcript(tmp_path, "dup-prefix", [
            _asst(t0, msg),
            _human(t0 + 60, "A1"),
        ])
        line = pr.typed_line({"session": "s1", "path": path}, _clock)
        assert "it names:" not in line
        assert "the tab had just written:" in line


def test_own_words_keep_semicolon_and_split_next_code():
    msg = "\n".join([
        "- A1: Stage files",
        "- A2: Run tests",
    ])
    _, got_semi = pr._chosen("A1: run git add .; keep staged", msg)
    assert got_semi == [("A1", "A1: run git add .; keep staged", "", True)]
    _, got_two = pr._chosen("A1: stage docs, A2: skip e2e", msg)
    assert got_two == [
        ("A1", "A1: stage docs", "", True),
        ("A2", "A2: skip e2e", "", True),
    ]
    _, got_semi_two = pr._chosen("A1: stage docs; A2: skip e2e", msg)
    assert got_semi_two == [
        ("A1", "A1: stage docs", "", True),
        ("A2", "A2: skip e2e", "", True),
    ]


def test_numeric_options_preserve_duplicate_detection_and_literal_globs():
    dup_num = "\n".join([
        "**First**",
        "1. Keep cache",
        "**Second**",
        "- 1. Deploy prod",
    ])
    assert pr._chosen("1", dup_num) == (["1"], [])
    glob_msg = "\n".join([
        "**Cleanup**",
        "- A1: Delete *.log",
        "- A2: Keep *.log",
    ])
    _, got_glob = pr._chosen("A1", glob_msg)
    assert got_glob[0][1] == "A1: Delete *.log"
    _, got_multi = pr._chosen("A1: delete logs\nonly after tests pass", glob_msg)
    assert got_multi == [("A1", "A1: delete logs only after tests pass", "Cleanup", True)]
