"""The report must name the time that it can explain, and must say "not known" for the rest."""

import json

import pytest
import run_state_io as rsi
import transcript_find as tf
import wait_report as wr
import wait_report_sessions as wrs

PLAN = "a-plan-2026-12-30"


def _at(minute):
    return f"2026-12-30T{10 + minute // 60:02}:{minute % 60:02}:00+00:00"


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _log(minute, event, sid="s01", **more):
    return {"ts": _at(minute), "event": event, "session_ids": [sid] if sid else [], **more}


def _row(minute, text, **more):
    return {"type": "user", "timestamp": _at(minute), "message": {"content": text}, **more}


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setenv(tf.ROOT_ENV, str(tmp_path / "claude"))
    monkeypatch.setenv("ANTIGRAVITY_HOME", str(tmp_path / "agy"))


@pytest.mark.parametrize(("rows", "why"), [
    ([_log(1, "verify_rework", gate="gate:cross-family-review-high")], "fix round after an AI review"),
    # The session gate has "review" in its name and is a test gate.
    ([_log(1, "verify_rework", gate="gate:code-review-gate")], "fix round after a test or check"),
    ([_log(1, "worktree_commit_rework")], "commit check failed"),
    ([_log(1, "redispatch")], "started again after a stop"),
    ([{"event": "dispatch_route", "session": "s01", "route": "workflow-no-result"}], "the agent returned no result"),
    ([_log(1, "batch_completed", result="PARTIAL")], "the closeout said PARTIAL"),
    ([_log(1, "batch_completed", result="DONE")], wr.NOT_KNOWN),
    ([_log(1, "redispatch"), _log(2, "dispatch_started")], wr.NOT_KNOWN),      # an older start used that cause
    ([_log(1, "redispatch", sid="s02")], wr.NOT_KNOWN),                        # another session's cause
])
def test_reason_of_a_repeated_start(rows, why):
    assert wr.start_reason(rows, "s01") == why


def _plan(tmp_path, orchestrator=None):
    who = {"orchestrator": orchestrator} if orchestrator else {}
    return _write(tmp_path / "_plans" / PLAN / "run.ndjson", [
        _log(0, "dispatch_started", **who),
        _log(20, "batch_completed", result="DONE"),
        _log(30, "gate_run", phase="verify", gate="gate:code-review-gate", seconds=600, queued_seconds=120),
        _log(30, "verify_rework", gate="gate:code-review-gate"),
        _log(90, "dispatch_started"),
        {"ts": _at(100), "event": "dispatch_route", "session": "s01", "route": "workflow-no-result"},
        _log(120, "plan_finish", sid=None),
    ]).parent


def test_time_that_nothing_explains_stays_not_known(tmp_path, capsys):
    m = wr.measure(_plan(tmp_path))
    assert m["total"] == {"build, first try": 1200, "waits for a free test slot": 120, "tests in plan sessions": 480,
                          "build lost: the agent returned no result": 600, wr.NOT_KNOWN: 4800}
    assert m["again"] == [("s01", "fix round after a test or check")]
    assert wr.main([str(tmp_path / "_plans" / PLAN)]) == 0
    out = capsys.readouterr().out
    assert "a reason for 33% of it" in out and "no session record" in out


def test_the_session_on_the_log_row_explains_the_rest(tmp_path):
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "x", "description": "Build the pack"}}
    _write(tmp_path / "claude" / "p" / "sess-1.jsonl", [
        _row(30, "go", origin={"kind": "human"}),
        {"type": "assistant", "timestamp": _at(31), "message": {"content": [use]}},
        _row(32, "x"),
        # A notice about a hook comes first and is not what ended the silence.
        _row(60, "<task-notification>a hook was skipped</task-notification>"),
        _row(60, "<task-notification><task-id>b</task-id><tool-use-id>t1</tool-use-id></task-notification>"),
        _row(90, "A1", origin={"kind": "human"}),
        _row(100, "x"),
        {"type": "system", "subtype": "scheduled_task_fire", "timestamp": _at(120)},
    ])
    m = wr.measure(_plan(tmp_path, "sess-1"))
    assert m["total"][wr.NOT_KNOWN] == 0 and (m["sessions"], m["missing"]) == (1, 0)
    assert m["total"][wrs.JOB + "another command"] == 28 * 60
    assert m["total"][wrs.OWNER] == 30 * 60 and m["total"]["waits for a timer"] == 20 * 60
    assert max(m["waits"])[1:] == (wrs.OWNER, "A1")
    assert wr.measure(_plan(tmp_path, "gone"))["missing"] == 1


def test_work_of_one_session_wins_over_the_wait_of_another(tmp_path):
    waits = _write(tmp_path / "a.jsonl", [_row(30, "x"), _row(90, "A1", origin={"kind": "human"})])
    works = _write(tmp_path / "b.jsonl", [_row(m, "x") for m in range(30, 61, 5)])
    total = wr.measure(_plan(tmp_path), claude=[waits, works])["total"]
    assert total[wrs.WORK] == 30 * 60 and total[wrs.OWNER] == 30 * 60


def test_antigravity_record_is_found_by_the_step_that_it_ran(tmp_path):
    def record(name, rows):
        _write(tmp_path / "agy" / "brain" / name / ".system_generated" / "logs" / "transcript.jsonl", rows)

    def step(command):
        return {"type": "PLANNER_RESPONSE", "created_at": _at(30), "tool_calls": [{"args": {"CommandLine": command}}]}

    record("ran", [
        step(f"python3 run.py apply /x/_plans/{PLAN}"),
        {"type": "GENERIC", "status": "RUNNING", "created_at": _at(31),
         "content": f"task id: ran/task-7\nTask Description: python3 run.py land /x/_plans/{PLAN}"},
        {"type": "SYSTEM_MESSAGE", "created_at": _at(60), "content": "[Message] sender=ran/task-7 finished"},
        {"type": "USER_INPUT", "created_at": _at(90), "content": "<USER_REQUEST>\n1\n</USER_REQUEST> <X>time</X>"},
    ])
    record("only-names-it", [{"type": "USER_INPUT", "created_at": _at(30), "content": f"run.py begin {PLAN}"},
                             step(f"cat run.py {PLAN}/PLAN.html")])
    m = wr.measure(_plan(tmp_path))
    assert m["sessions"] == 1
    assert m["total"][wrs.JOB + "a plan step (run.py)"] == 29 * 60 and m["total"][wrs.OWNER] == 30 * 60
    assert max(m["waits"])[2].strip() == "1"


def test_each_log_row_names_the_session_that_runs_the_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1")
    rsi.log_event(tmp_path, "x")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    rsi.log_event(tmp_path, "x")
    one, two = map(json.loads, (tmp_path / "run.ndjson").read_text().split("\n")[:2])
    assert one["orchestrator"] == "sess-1" and "orchestrator" not in two


def test_a_folder_with_no_run_is_not_measured(tmp_path, capsys):
    assert wr.main([str(tmp_path)]) == 1
    assert "not measured" in capsys.readouterr().err


def test_a_build_with_a_result_wins_over_a_lost_build(tmp_path):
    """`begin` stamps the whole batch: s02 waited for a place while s01 was built."""
    plan = _write(tmp_path / "_plans" / PLAN / "run.ndjson", [
        _log(0, "dispatch_started"), _log(0, "dispatch_started", sid="s02"),
        _log(40, "batch_completed", result="DONE"),
        {"ts": _at(60), "event": "dispatch_route", "session": "s02", "route": "workflow-no-result"},
        _log(60, "plan_finish", sid=None),
    ]).parent
    total = wr.measure(plan)["total"]
    assert (total["build, first try"], total[wr.LOST]) == (40 * 60, 20 * 60)
