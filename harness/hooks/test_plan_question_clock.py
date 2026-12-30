"""The --auto plan clock leaves out the time a question to the owner is open."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).with_name("plan-question-clock.py")
sys.path[:0] = [str(HOOK.parent), str(HOOK.parent.parent / "skills" / "plan-execute" / "scripts")]

import auto_policy_state as aps  # noqa: E402
import compact_store  # noqa: E402


def test_a_closed_wait_is_not_counted_and_an_open_one_is(tmp_path):
    aps.clock_start(tmp_path, "s01", now=0)
    aps.clock_question(tmp_path, "open", now=100)
    assert aps.clock_elapsed(tmp_path, "s01", now=500)["plan_active_elapsed_s"] == 500
    aps.clock_question(tmp_path, "close", now=400)
    aps.clock_question(tmp_path, "close", now=450)  # a second close records nothing
    got = aps.clock_elapsed(tmp_path, "s01", now=500)
    assert got["plan_active_elapsed_s"] == got["session_active_elapsed_s"] == 200
    aps.clock_pause(tmp_path, now=500)
    aps.clock_question(tmp_path, "open", now=600)  # a question while paused subtracts nothing
    aps.clock_question(tmp_path, "close", now=900)
    assert aps.clock_elapsed(tmp_path, now=1000)["plan_active_elapsed_s"] == 200


def run(tmp_path, event, **extra):
    env = {**os.environ, "HOME": str(tmp_path)}
    payload = {"session_id": "sess", "cwd": str(tmp_path), "hook_event_name": event, **extra}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), env=env,
                          capture_output=True, text=True, check=True)


def test_the_hook_finds_the_plan_of_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    plan = tmp_path / "plan"
    plan.mkdir()
    aps.clock_start(plan, "s01")
    run(tmp_path, "PreToolUse")  # no record for this session: nothing happens
    compact_store.write_policy("sess", {"plan_dir": "plan"})
    assert run(tmp_path, "PreToolUse").stderr == ""
    run(tmp_path, "PostToolUse")
    assert len(json.loads((plan / "_auto_clock.json").read_text())["waits"]) == 1


def test_a_box_becomes_text_only_while_a_coordinator_runs(tmp_path):
    assert run(tmp_path, "PreToolUse").stdout == ""
    alive = tmp_path / ".gearbox-state" / "dispatch" / "coordinator-alive"
    alive.parent.mkdir(parents=True)
    alive.touch()
    said = json.loads(run(tmp_path, "PreToolUse").stdout)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and "Needs you: decision A" in said["permissionDecisionReason"]
    assert run(tmp_path, "PostToolUse").stdout == ""
    old = time.time() - 3600
    os.utime(alive, (old, old))
    assert run(tmp_path, "PreToolUse").stdout == ""                    # the coordinator ended: boxes open again


def test_the_page_reads_the_form_that_the_hook_asks_for():
    root = HOOK.parent.parent
    code = ("import importlib.util, sys; sys.path[:0] = sys.argv[1:3]; import questions, coordinate_state as cs\n"
            "spec = importlib.util.spec_from_file_location('hook', sys.argv[3]); hook = importlib.util.module_from_spec(spec); spec.loader.exec_module(hook)\n"
            "card, = questions.cards(hook.AS_TEXT); assert card['pick'] == 'A1' and len(card['options']) == 2 and hook.ALIVE == cs.ALIVE")
    subprocess.run([sys.executable, "-c", code, str(root / "scripts" / "run_board"), str(root / "scripts"), str(HOOK)], check=True, capture_output=True, text=True)


def chat(tmp_path, monkeypatch, reply, *, tasks=(), answer="yes, go"):
    """One Stop with `reply`, then the next prompt; the recorded waits."""
    monkeypatch.setenv("HOME", str(tmp_path))
    plan = tmp_path / "plan"
    plan.mkdir(exist_ok=True)
    aps.clock_start(plan, "s01")
    compact_store.write_policy("sess", {"plan_dir": "plan"})
    assert run(tmp_path, "Stop", last_assistant_message=reply, background_tasks=list(tasks)).stderr == ""
    assert run(tmp_path, "UserPromptSubmit", prompt=answer).stdout == ""
    return len(json.loads((plan / "_auto_clock.json").read_text()).get("waits", []))


@pytest.mark.parametrize("reply,waits", [
    ("Done.\nNext: x. Needs you: pick A or B", 1),
    ("**Needs you:** the AWS login", 1),
    ("Done.\nNext: x. Needs you: nothing", 0),
    ("Quoted 'Needs you: a pick' above.\nNeeds you: Nothing.", 0),
    ("No such line.", 0),
])
def test_a_chat_question_is_not_counted(tmp_path, monkeypatch, reply, waits):
    assert chat(tmp_path, monkeypatch, reply) == waits


def test_an_automatic_prompt_ends_the_wait_and_a_running_worker_opens_none(tmp_path, monkeypatch):
    note = "<task-notification>\n<task-id>b1</task-id>\n</task-notification>"
    ask = "Needs you: pick A or B"
    assert chat(tmp_path, monkeypatch, ask, tasks=[{"status": "running"}], answer=note) == 0
    assert chat(tmp_path, monkeypatch, ask, tasks=[{"status": "completed"}], answer=note) == 1
    run(tmp_path, "PostToolUse")  # nothing is left open behind the notification
    assert len(json.loads((tmp_path / "plan" / "_auto_clock.json").read_text())["waits"]) == 1


def test_a_reply_without_a_question_forgets_an_open_wait(tmp_path):
    aps.clock_start(tmp_path, "s01", now=0)
    aps.clock_question(tmp_path, "open", now=100)
    aps.clock_question(tmp_path, "drop", now=200)
    aps.clock_question(tmp_path, "close", now=300)
    assert aps.clock_elapsed(tmp_path, now=400)["plan_active_elapsed_s"] == 400


@pytest.mark.parametrize("event", ["Stop", "UserPromptSubmit"])
def test_a_failing_hook_does_not_block(tmp_path, monkeypatch, event):
    monkeypatch.setenv("HOME", str(tmp_path))
    plan = tmp_path / "plan"
    plan.mkdir()
    (plan / "_auto_clock.json").write_text("not json")
    compact_store.write_policy("sess", {"plan_dir": "plan"})
    got = run(tmp_path, event, last_assistant_message="Needs you: A")
    assert got.returncode == 0 and got.stdout == "" and "stays on the plan clock" in got.stderr
