"""A silent agent is stopped after 20 minutes; one that works, waits for its own command or has no internet is not.

    pytest skills/plan-execute/scripts/test_agent_silence.py -q
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import agent_silence as ags  # noqa: E402
import dispatch_limits as dl  # noqa: E402
from _land_fixture import build_repo, run_cli  # noqa: E402

MIN = 60
CALL = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}}
RESULT = {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}


def _row(kind, *blocks, **more):
    return {"type": kind, "message": {"content": list(blocks)}, **more}


class Run:
    """One session folder with agent records, a clock and an internet connection."""

    def __init__(self, tmp_path):
        self.now, self.online, self.root = 0, True, tmp_path
        self.watch = ags.Watch(ags.mark("s01", 99), "sess", tmp_path, lambda: self.now, lambda: self.online)
        self.write("a1", _row("user", {"type": "text", "text": f"TIME LIMIT {ags.mark('s01', 99)}: work"}))

    def write(self, agent, *rows, folder="workflows/wf_1"):
        f = self.root / "proj" / "sess" / "subagents" / folder / f"agent-{agent}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as out:
            out.writelines(json.dumps(r) + "\n" for r in rows)

    def after(self, minutes):
        """The answer of the last 30-second check of the next `minutes`."""
        said = [self._tick() for _ in range(minutes * 2)]
        return any(said)

    def _tick(self):
        self.now += 30
        return self.watch.silent()


@pytest.fixture
def run(tmp_path):
    r = Run(tmp_path)
    assert not r.watch.silent()
    return r


def test_a_repeated_request_for_20_minutes_is_silence(run):
    run.write("a1", _row("assistant", CALL), _row("user", RESULT))
    assert not run.after(1)
    for _ in range(9):
        run.write("a1", {"type": "api-request"}, {"type": "system", "subtype": "api_error"})
        assert not run.after(2)
    assert run.after(2)


@pytest.mark.parametrize("rows", [
    [_row("assistant", CALL)],                                                      # a long test that still runs
    [_row("assistant", CALL, {**CALL, "id": "t2"}), _row("user", RESULT)],          # one of two commands still runs
    [_row("assistant", CALL), _row("user", {**RESULT, "content": "(dispatched #54)"})],          # a REPL command runs
    [_row("assistant", {"type": "text", "text": "I wait for the test in the background."})],     # its turn ended
    [_row("assistant", {**CALL, "name": "StructuredOutput"}), _row("user", RESULT)],             # it gave its result
    [_row("assistant", CALL), _row("user", RESULT), {"type": "attachment", "attachment": {"hookEvent": "SubagentStop"}}],
    [_row("assistant", CALL), _row("user", RESULT), _row("assistant", isApiErrorMessage=True)],  # it gave up
    [],                                                                             # it waits in the queue of its run
])
def test_an_agent_that_runs_a_command_or_ended_is_silent_only_after_it_goes_on(run, rows):
    run.write("a1", *rows)
    assert not run.after(55)
    ended = '<event kind="repl-eval" eval="54" status="settled">'
    run.write("a1", {"type": "attachment", "attachment": {"type": "poll_events", "envelopes": [ended]}},
              _row("user", RESULT, {**RESULT, "tool_use_id": "t2"}),
              _row("assistant", {**CALL, "id": "t3"}), _row("user", {**RESULT, "tool_use_id": "t3"}))
    assert not run.after(19) and run.after(2)


def test_the_time_counts_again_from_each_step(run):
    run.write("a1", _row("assistant", CALL))
    assert not run.after(40)
    run.write("a1", _row("user", RESULT))
    assert not run.after(19) and run.after(2)


def test_a_repl_command_ends_with_its_own_event(run):
    event = '<event nonce="x" kind="repl-eval" at="t" eval="54" ms="9" status="{}">'
    run.write("a1", _row("assistant", CALL), _row("user", {**RESULT, "content": "(dispatched #54)"}),
              {"type": "attachment", "attachment": {"type": "poll_events", "envelopes": [event.format("late")]}})
    assert not run.after(30)
    run.write("a1", {"type": "attachment", "attachment": {"type": "poll_events", "envelopes": [event.format("settled")]}})
    assert not run.after(19) and run.after(2)


def test_a_refused_result_makes_the_agent_go_on(run):
    run.write("a1", _row("assistant", {**CALL, "name": "StructuredOutput"}), _row("user", {**RESULT, "is_error": True}))
    assert run.after(21)


def test_time_with_no_internet_is_no_silence(run):
    run.write("a1", _row("assistant", CALL), _row("user", RESULT))
    run.online = False
    assert not run.after(45)
    run.online = True
    assert not run.after(19) and run.after(2)


def test_a_workflow_is_not_stopped_while_another_member_works(run):
    run.write("a1", _row("assistant", CALL), _row("user", RESULT))
    run.write("b2", _row("assistant", CALL))
    run.write("c3", _row("assistant", CALL), folder="workflows/wf_2")               # another run counts for nothing
    assert not run.after(30)
    run.write("b2", _row("user", RESULT), _row("assistant", {"type": "text", "text": "Done."}))
    assert run.after(2)


def test_a_half_written_or_foreign_record_is_no_silence(tmp_path):
    r = Run(tmp_path)
    r.write("zz", _row("assistant", CALL), _row("user", RESULT))
    with (tmp_path / "proj/sess/subagents/workflows/wf_1/agent-a1.jsonl").open("a") as f:
        f.write(json.dumps(_row("assistant", CALL))[:40])
    assert not r.after(30)
    assert not ags.Watch(ags.mark("s01", 99), None, tmp_path).silent()


def test_the_timer_names_a_silent_worker_and_a_broken_check_leaves_the_time_limit(monkeypatch, capsys):
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    monkeypatch.setattr(ags.Watch, "silent", lambda self: self.words == b"(dispatch s01-99999999999)")
    assert dl.main(["99999999999", "s01"]) == 0
    assert capsys.readouterr().out.startswith("SILENT s01")

    clock = iter([10.0] * 6 + [100.0] * 3)

    def broken(self):
        raise OSError("no")
    monkeypatch.setattr(ags.Watch, "silent", broken)
    monkeypatch.setattr(dl.time, "time", lambda: next(clock))
    assert dl.main(["50", "s01"]) == 0
    said = capsys.readouterr()
    assert said.out.startswith("SESSION LIMIT") and "silence check failed" in said.err


def test_a_plan_that_started_earlier_keeps_its_old_rule(tmp_path, monkeypatch):
    assert ags.covers(tmp_path)
    for day, new in (("2026-12-30T14:34:45+00:00", False), ("2026-12-31T09:00:00+00:00", True)):
        (tmp_path / "run.ndjson").write_text(json.dumps({"event": "dispatch_started", "ts": day}) + "\n")
        assert ags.covers(tmp_path) is new
    monkeypatch.setenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", "60")
    old, new = ({"id": "s01", "backend": "claude", "prompt_text": "Work."} for _ in "12")
    dl.stamp(old, now=0, watched=False)
    dl.stamp(new, now=0)
    assert old["prompt_text"].startswith("TIME LIMIT: you") and "(dispatch s01-3600)" in new["prompt_text"]
    assert old["limit_cmd"] == new["limit_cmd"]


def test_the_work_of_a_stopped_agent_is_there_for_the_second_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", "60")
    plan = build_repo(tmp_path, built=True)["plans"]["plan-a"]
    rc, first = run_cli("begin", plan, "--sessions", "s01")
    assert rc == 0, first
    member = first["batch"][0]
    assert (ags.mark("s01", member["deadline_epoch"]) in member["prompt_text"]) is ags.covers(plan)
    tree = Path(__import__("plan_scope").plan_worktree(plan))
    (tree / "src" / "a.py").write_text("A = 2  # half of the work\n")
    (tree / "src" / "new.py").write_text("NEW = 1\n")
    assert run_cli("record-receipt", plan, "--session", "s01", "--agent-id", "none", "--route", "workflow-no-result")[0] == 0
    assert run_cli("release", plan)[0] == 0
    assert run_cli("plan", plan, "--session", "s01")[0] == 0
    rc, second = run_cli("begin", plan, "--sessions", "s01")
    assert rc == 0 and second["batch"][0]["id"] == "s01", second
    assert Path(__import__("plan_scope").plan_worktree(plan)) == tree
    changed = subprocess.run(["git", "status", "--porcelain", "src"], cwd=tree, capture_output=True, text=True, check=True)
    assert changed.stdout == " M src/a.py\n?? src/new.py\n"
    assert "half of the work" in (tree / "src" / "a.py").read_text()
