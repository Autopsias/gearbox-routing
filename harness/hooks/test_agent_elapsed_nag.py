#!/usr/bin/env python3
"""Self-check for agent-elapsed-nag.py.

Carries its own controls:
a KNOWN NEGATIVE (nothing dispatched, and a fresh dispatch) must stay silent,
and a KNOWN POSITIVE (a dispatch 31 minutes old) must speak. A check that only
ever asserts silence would pass on a hook that does nothing at all.

Run: python3 hooks/test_agent_elapsed_nag.py
"""

import time
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "agent-elapsed-nag.py")

spec = importlib.util.spec_from_file_location("nag", HOOK)
assert spec is not None and spec.loader is not None
nag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nag)

SESSION = "selfcheck-session"


def backdate(root, minutes):
    path = os.path.join(root, SESSION + ".json")
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    d["starts"] = [[k, t - minutes * 60, b] for k, t, b in d["starts"]]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(d, fh)


def emitted(mode, payload):
    """Drive main() end to end and return what it wrote to stdout."""
    old_in, old_out, old_argv = sys.stdin, sys.stdout, sys.argv
    sys.stdin = io.StringIO(json.dumps(payload))
    sys.stdout = io.StringIO()
    sys.argv = ["agent-elapsed-nag.py", mode]
    try:
        nag.main()
        return sys.stdout.getvalue().strip()
    finally:
        sys.stdin, sys.stdout, sys.argv = old_in, old_out, old_argv


def bg_age(root, minutes):
    path = os.path.join(root, "bg-session.bash.json")
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    for v in d.values():
        v["t"] -= minutes * 60
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(d, fh)


def start_agent(sid, agent_id):
    """The Agent call, as PreToolUse sees it: it has a tool_use_id and no agent_id yet."""
    nag.run("pre", {"session_id": sid, "tool_name": "Agent", "tool_use_id": f"toolu_{agent_id}",
                    "tool_input": {"run_in_background": True}})


def stop_agent(sid, agent_id, call=True):
    """SubagentStop, with the .meta.json Claude Code writes beside the agent's transcript."""
    base = os.path.join(os.environ["CLAUDE_AGENT_NAG_ROOT"], f"agent-{agent_id}")
    if call:
        with open(base + ".meta.json", "w", encoding="utf-8") as fh:
            json.dump({"toolUseId": f"toolu_{agent_id}"}, fh)
    assert nag.run("stop", {"session_id": sid, "agent_id": agent_id,
                            "agent_transcript_path": base + ".jsonl"}) is None


@contextlib.contextmanager
def _temp_nag_root():
    old = os.environ.get("CLAUDE_AGENT_NAG_ROOT")
    with tempfile.TemporaryDirectory() as root:
        os.environ["CLAUDE_AGENT_NAG_ROOT"] = root
        try:
            yield root
        finally:
            if old is None:
                os.environ.pop("CLAUDE_AGENT_NAG_ROOT", None)
            else:
                os.environ["CLAUDE_AGENT_NAG_ROOT"] = old


def test_a_long_background_limit_arms_the_reminder_again():
    with _temp_nag_root():
        def start(tid, **ti):
            return nag.run("pre", {"session_id": "long", "tool_name": "Bash", "tool_use_id": tid,
                                   "tool_input": {"command": "x", "run_in_background": True, **ti}})
        assert start("t1")
        assert start("t2", timeout=1799999) is None
        assert "CronCreate" in (start("t3", timeout=1800000) or "")


def test_a_wait_inside_the_turn_needs_no_timer():
    for hint in (nag.arm_timer(), nag.bg_arm_timer()):
        no_timer, _, timer = hint.partition("If you end the turn")
        assert "Yield tool? Then set no timer" in no_timer and "CronCreate" in timer


def test_background_bash():
    with _temp_nag_root() as root:
        sid = "bg-session"

        def mk(tid="t1", **ti):
            return {"session_id": sid, "tool_name": "Bash", "tool_use_id": tid, "tool_input": ti}

        other = {"session_id": sid, "tool_name": "Read", "tool_input": {}}
        # foreground Bash (flag absent or false) never arms or tracks
        assert nag.run("pre", mk(command="ls")) is None
        assert nag.run("pre", mk(command="ls", run_in_background=False)) is None
        assert not os.path.exists(os.path.join(root, sid + ".bash.json"))
        # start returns the wake-up context
        text = nag.run("pre", mk(command="sleep 9999", run_in_background=True))
        assert text and "CronCreate" in text and "30 minutes" in text
        assert nag.run("pre", mk("t2", command="sleep 1", run_in_background=True)) is None, \
            "the arm-a-timer text repeated in one session"
        nag.run("stopbg", {"session_id": sid, "background_tasks": [{"status": "running", "command": "sleep 9999"}]})
        assert nag.run("pre", other) is None, "spoke at 0 minutes"
        bg_age(root, 5)
        assert nag.run("pre", other) is None, "spoke for a 5-minute task"
        bg_age(root, 26)
        text = nag.run("pre", other)
        assert text and "31 minutes" in text and "sleep 9999" in text
        assert nag.run("pre", other) is None, "nagged twice in one bucket"
        # Stop snapshot still lists it: kept
        run_ = {"session_id": sid, "background_tasks": [{"status": "running", "command": "sleep 9999"}]}
        nag.run("stopbg", run_)
        bg_age(root, 31)
        assert nag.run("pre", other), "dropped a task that is still running"
        # gone from the Stop list: silent after
        bg_age(root, 31)
        nag.run("stopbg", {"session_id": sid, "background_tasks": []})
        assert nag.run("pre", other) is None, "nagged about a finished task"
        # a Stop payload without the field leaves entries alone
        nag.run("pre", mk(command="x", run_in_background=True))
        bg_age(root, 31)
        nag.run("stopbg", {"session_id": sid})
        assert nag.run("pre", other), "dropped entry without a background_tasks field"
        # older than 24 h: dropped, silent
        bg_age(root, 25 * 60)
        assert nag.run("pre", other) is None, "nagged about a 24h+ task"
        # same command twice: Stop keeps as many entries as it shows running, newest first.
        # A re-run after a failure is the common twin, and the ended one is the older; its
        # start time must not date the reminder (2026-11-17: 63 minutes said, 20 real).
        def bgs(tid, cmd):
            return {"session_id": sid, "tool_name": "Bash", "tool_use_id": tid,
                    "tool_input": {"command": cmd, "run_in_background": True}}

        def kept():
            with open(os.path.join(root, sid + ".bash.json"), encoding="utf-8") as fh:
                return sorted(json.load(fh))
        one = {"status": "running", "command": "pytest"}
        nag.run("pre", bgs("p1", "pytest"))
        bg_age(root, 60)
        nag.run("pre", bgs("p2", "pytest"))
        nag.run("stopbg", {"session_id": sid, "background_tasks": [one, one]})
        assert kept() == ["p1", "p2"], "dropped a twin while both run"
        nag.run("stopbg", {"session_id": sid, "background_tasks": [one]})
        assert kept() == ["p2"], "kept the ended twin's start time"
        assert nag.run("pre", other) is None, "reminded with the ended twin's 60 minutes"
        bg_age(root, 31)
        text = nag.run("pre", other)
        assert text and "31 minutes" in text, f"newer running twin lost its reminder: {text}"
        nag.run("stopbg", {"session_id": sid, "background_tasks": []})
        assert nag.run("pre", other) is None, "nagged after every twin ended"
        # ended mid-turn (no Stop since): the finished notice in the transcript drops it
        transcript = os.path.join(root, "t.jsonl")
        with open(transcript, "w", encoding="utf-8") as fh:
            fh.write('{"x": "<task-notification><tool-use-id>e1</tool-use-id><status>completed</status>"}\n')
        seen = {**other, "transcript_path": transcript}
        nag.run("pre", bgs("e2", "still running"))
        bg_age(root, 31)
        assert nag.run("pre", seen), "known positive: a command with no finished notice is reminded"
        nag.run("stopbg", {"session_id": sid, "background_tasks": []})
        nag.run("pre", bgs("e1", "docker build"))
        bg_age(root, 261)
        assert nag.run("pre", seen) is None, "reminded about a command whose finished notice is in the transcript"
        assert kept() == [], "kept an ended command"
        # parallel starts: the lock keeps every task
        nag.run("stopbg", {"session_id": sid, "background_tasks": []})
        threads = [threading.Thread(target=nag.run, args=("pre", bgs(f"c{i}", f"job {i}"))) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        with open(os.path.join(root, sid + ".bash.json"), encoding="utf-8") as fh:
            assert len(json.load(fh)) == 8, "a parallel start lost a task"
        # the agent FIFO is untouched by all of this
        assert nag.run("pre", {"session_id": sid, "tool_name": "Agent", "tool_input": {"run_in_background": False}}) is None
        # malformed input exits clean with no output
        for raw in ("", "not json", "[]", '{"tool_input": 5}'):
            old_in, old_out, old_argv = sys.stdin, sys.stdout, sys.argv
            sys.stdin, sys.stdout, sys.argv = io.StringIO(raw), io.StringIO(), ["x", "pre"]
            try:
                nag.main()
                assert sys.stdout.getvalue() == ""
            finally:
                sys.stdin, sys.stdout, sys.argv = old_in, old_out, old_argv


def test_a_workflow_start_arms_the_reminder():
    with _temp_nag_root():
        got = nag.run("pre", {"session_id": "wf", "tool_name": "Workflow", "tool_input": {"script": "x"}})
        assert got.split(" Now is ")[0] == nag.arm_timer().split(" Now is ")[0]


def test_empty_transcript_keeps_the_entry():
    """An empty transcript cannot be memory-mapped; the entry must stay (fail open), not raise."""
    with tempfile.TemporaryDirectory() as root:
        empty = os.path.join(root, "empty.jsonl")
        open(empty, "w").close()
        bg = {"e4": {"t": 1.0, "cmd": "long job", "bucket": 0}}
        assert nag._drop_ended(bg, empty) == bg
        with open(empty, "w", encoding="utf-8") as fh:
            fh.write("<tool-use-id>e4</tool-use-id>\n")
        assert nag._drop_ended(bg, empty) == {}, "known positive: a finished notice drops the entry"


def test_a_refused_command_is_not_reported_running():
    """2026-12-24: "running 30 minutes" named a test command that a guard had refused at the start."""
    bg = {"no": {"t": 1.0, "cmd": "refused", "bucket": 0}, "yes": {"t": 1.0, "cmd": "started", "bucket": 0}}
    rows = [{"type": "tool_result", "is_error": True, "content": "PreToolUse:Bash hook error", "tool_use_id": "no"},
            {"type": "tool_result", "is_error": False, "content": "running in background", "tool_use_id": "yes"}]
    with _temp_nag_root() as root:
        path = os.path.join(root, "t.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps({"message": {"content": [r]}}, separators=(",", ":")) + "\n" for r in rows)
        assert list(nag._drop_ended(bg, path)) == ["yes"]


def test_a_stopped_command_is_not_reported_running():
    """2026-12-25: "running 33 minutes" named a command that TaskStop had ended half an hour before."""
    bg = {k: {"t": 1.0, "cmd": k, "bucket": 0} for k in ("new", "old", "runs")}
    rows = [{"type": "tool_result", "content": '{"resultType":"task","taskId":"b40fv","status":"working"}', "tool_use_id": "new"},
            {"type": "tool_result", "content": "Command running in background with ID: b77ab. Output", "tool_use_id": "old"},
            {"type": "tool_result", "content": '{"resultType":"task","taskId":"b40fv2","status":"working"}', "tool_use_id": "runs"},
            {"type": "tool_result", "content": '{"message":"Successfully stopped task: b40fv (merge)"}', "tool_use_id": "s1"},
            {"type": "tool_result", "content": '{"message":"Successfully stopped task: b77ab (tests)"}', "tool_use_id": "s2"}]
    with _temp_nag_root() as root:
        path = os.path.join(root, "t.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps({"message": {"content": [r]}}, separators=(",", ":")) + "\n" for r in rows)
        assert list(nag._drop_ended(bg, path)) == ["runs"]


def test_a_turn_end_with_a_running_command_and_no_timer_is_asked_once():
    with _temp_nag_root():
        def start(cmd, key):
            nag.run("pre", {"session_id": SESSION, "tool_name": "Bash", "tool_use_id": key,
                            "tool_input": {"command": cmd, "run_in_background": True}})

        def stop(cmd, **extra):
            return emitted("stopbg", {"session_id": SESSION, "session_crons": [],
                                      "last_assistant_message": "The suite takes about 15 minutes.",
                                      "background_tasks": [{"status": "running", "command": cmd}], **extra})

        start("make test", "a")
        for quiet in ("Done.", "It ran for 40 minutes.", "About 3 minutes left.", "He asked about 20 minutes ago."):
            assert stop("make test", last_assistant_message=quiet) == ""
        assert stop("make test", stop_hook_active=True) == ""
        assert stop("make test", session_crons=[{"id": "1", "recurring": False}]) == ""
        assert emitted("stopbg", {"session_id": SESSION,
                                  "background_tasks": [{"status": "running", "command": "make test"}]}) == ""
        out = json.loads(stop("make test"))
        assert out["decision"] == "block" and "make test" in out["reason"]
        assert stop("make test") == ""  # once per command
        wait = "python3 ~/.claude/scripts/coordinate_state.py --wait --since 1.0"
        start(wait, "b")
        assert stop(wait) == ""  # no planned end


def test_nag_tests_restore_env_var():
    before = os.environ.get("CLAUDE_AGENT_NAG_ROOT")
    test_background_bash()
    assert os.environ.get("CLAUDE_AGENT_NAG_ROOT") == before


def test_main_session_dispatch_reminders():
    with _temp_nag_root() as root:
        bash = {"session_id": SESSION, "tool_name": "Bash"}
        agent = {"session_id": SESSION, "tool_name": "Agent",
                 "tool_input": {"run_in_background": False}}
        bg_agent = {"session_id": SESSION, "tool_name": "Agent"}

        # KNOWN NEGATIVE 1: nothing dispatched at all.
        assert nag.run("pre", bash) is None, "spoke with no dispatch open"

        # KNOWN NEGATIVE 2: a foreground dispatch that just started.
        assert nag.run("pre", {**agent, "tool_use_id": "toolu_fg"}) is None, "a foreground dispatch call spoke"

        # KNOWN POSITIVE: a background dispatch (the default) asks for a +30 min timer,
        # because an idle orchestrator runs no tools for this hook to speak through.
        text = nag.run("pre", {**bg_agent, "tool_use_id": "toolu_bg1"})
        assert text and "CronCreate" in text and "30 minutes" in text, f"no timer prompt: {text!r}"
        assert nag.run("pre", {**bg_agent, "tool_use_id": "toolu_bg2"}) is None, \
            "the arm-a-timer text repeated in one session"
        for done in ("fg", "bg1", "bg2"):
            stop_agent(SESSION, done)
        start_agent(SESSION, "a1")
        assert nag.run("pre", bash) is None, "spoke before 30 minutes"

        # KNOWN POSITIVE: the same dispatch, 31 minutes old.
        backdate(root, 31)
        text = nag.run("pre", bash)
        assert text and "31 minutes" in text, f"stayed silent past 30 minutes: {text!r}"

        # No repeat inside the same 30-minute bucket.
        assert nag.run("pre", bash) is None, "nagged twice in one bucket"

        # Speaks again at the next bucket.
        backdate(root, 31)
        text = nag.run("pre", bash)
        assert text and "62 minutes" in text, f"missed the second bucket: {text!r}"

        # SubagentStop clears it; silence returns.
        stop_agent(SESSION, "a1")
        assert nag.run("pre", bash) is None, "still nagging after the agent stopped"

        # Two open dispatches name the count.
        start_agent(SESSION, "a2")
        start_agent(SESSION, "a3")
        backdate(root, 31)
        text = nag.run("pre", bash)
        assert "2 dispatches open" in text, f"lost the dispatch count: {text!r}"

        # main() emits exactly one JSON object, in the shape the docs specify.
        backdate(root, 31)
        out = emitted("pre", bash)
        assert out.count("\n") == 0, "emitted more than one JSON object"
        got = json.loads(out)["hookSpecificOutput"]
        assert got["hookEventName"] == "PreToolUse"
        assert "[cost]" in got["additionalContext"]

        # Silence is EMPTY stdout, not an empty JSON object.
        assert emitted("pre", bash) == "", "spoke inside the same bucket"

        # A bad payload must never raise.
        assert emitted("pre", {}) == ""


def test_subagent_pre_does_not_consume_dispatch_reminder():
    with _temp_nag_root() as root:
        sid = "sub-dispatch-bucket"
        start_agent(sid, "agent-1")
        path = os.path.join(root, sid + ".json")
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        d["starts"] = [[k, t - 31 * 60, b] for k, t, b in d["starts"]]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(d, fh)

        # Sub-agent tool call stays silent and must not consume the 30-minute bucket.
        sub_call = {"session_id": sid, "agent_id": "agent-1", "tool_name": "Read", "tool_input": {}}
        assert nag.run("pre", sub_call) is None

        # Next main-session tool call still receives the 30-minute dispatch reminder.
        main_call = {"session_id": sid, "tool_name": "Read", "tool_input": {}}
        text = nag.run("pre", main_call)
        assert text and "31 minutes" in text, f"subagent consumed dispatch reminder: {text!r}"


def test_subagent_pre_does_not_consume_background_command_reminder():
    with _temp_nag_root() as root:
        sid = "sub-bg-bucket"
        nag.run("pre", {"session_id": sid, "tool_name": "Bash", "tool_use_id": "bg1",
                        "tool_input": {"command": "pytest -q", "run_in_background": True}})
        path = os.path.join(root, sid + ".bash.json")
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        d["bg1"]["t"] -= 31 * 60
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(d, fh)

        # Sub-agent tool call stays silent and must not consume the per-entry bucket.
        sub_call = {"session_id": sid, "agent_id": "agent-1", "tool_name": "Read", "tool_input": {}}
        assert nag.run("pre", sub_call) is None

        # Next main-session tool call still receives the 30-minute background command reminder.
        main_call = {"session_id": sid, "tool_name": "Read", "tool_input": {}}
        text = nag.run("pre", main_call)
        assert text and "31 minutes" in text and "pytest -q" in text, \
            f"subagent consumed background reminder: {text!r}"


def test_subagent_pre_does_not_consume_agent_first_time_marker():
    with _temp_nag_root():
        sid = "sub-first-time-agent"
        # Sub-agent background Agent dispatch: emits nothing, leaves 'agent' marker unused.
        sub_agent = {"session_id": sid, "agent_id": "agent-1", "tool_name": "Agent",
                     "tool_input": {"run_in_background": True}}
        assert nag.run("pre", sub_agent) is None

        # Next main-session background Agent dispatch still gets the one-time arm-a-timer text.
        main_agent = {"session_id": sid, "tool_name": "Agent", "tool_input": {"run_in_background": True}}
        text = nag.run("pre", main_agent)
        assert text and "CronCreate" in text, f"subagent consumed agent first_time marker: {text!r}"


def test_subagent_pre_does_not_consume_bash_first_time_marker():
    with _temp_nag_root() as root:
        sid = "sub-first-time-bash"
        # Sub-agent background Bash start: records entry, emits nothing, leaves 'bash' marker unused.
        sub_bash = {"session_id": sid, "agent_id": "agent-1", "tool_name": "Bash", "tool_use_id": "sb1",
                    "tool_input": {"command": "make test", "run_in_background": True}}
        assert nag.run("pre", sub_bash) is None
        stored = nag.bg_load(os.path.join(root, sid + ".bash.json"))
        assert "sb1" in stored and stored["sb1"]["bucket"] == 0, \
            "subagent background Bash entry was not recorded"

        # Next main-session background Bash start still gets the one-time arm-a-timer text.
        main_bash = {"session_id": sid, "tool_name": "Bash", "tool_use_id": "mb1",
                     "tool_input": {"command": "make build", "run_in_background": True}}
        text = nag.run("pre", main_bash)
        assert text and "CronCreate" in text, f"subagent consumed bash first_time marker: {text!r}"


def _open(root, sid):
    return [e[0] for e in nag.load(os.path.join(root, sid + ".json"))]


def test_another_agents_stop_keeps_the_dispatch():
    """2026-12-14: a 34-minute dispatch was cleared after one minute by another agent's stop.
    Read only what the model sees."""
    with _temp_nag_root():
        sid = "stop-by-call"
        start_agent(sid, "long")
        stop_agent(sid, "other", call=False)  # an agent this hook never counted: no record
        stop_agent(sid, "nested")             # a record that names another call
        nag.run("stop", {"session_id": sid})  # no agent_id: names nobody
        real = time.time
        nag.time.time = lambda: real() + 31 * 60
        try:
            call = {"session_id": sid, "tool_name": "Read", "tool_input": {}}
            text = nag.run("pre", call)
            assert text and "31 minutes" in text, f"another agent's stop dropped the dispatch: {text!r}"
            stop_agent(sid, "long")
            nag.time.time = lambda: real() + 62 * 60
            assert nag.run("pre", call) is None, "reminded about a stopped agent"
        finally:
            nag.time.time = real


def test_a_resumed_agent_is_counted_again():
    """A SendMessage to an agent id resumes it; a message to a peer or by name does not."""
    with _temp_nag_root() as root:
        sid, agent = "resume", "a05dd22a4f6b1c082"

        def send(to):
            nag.run("pre", {"session_id": sid, "tool_name": "SendMessage", "tool_input": {"to": to}})
        send("main")
        send("uds:/tmp/peer.sock")
        assert _open(root, sid) == []
        send(agent)
        send(agent)
        assert _open(root, sid) == [agent]
        stop_agent(sid, agent)
        assert _open(root, sid) == []


def test_a_reminded_agent_that_stops_does_not_mute_the_next():
    with _temp_nag_root() as root:
        sid = "per-entry-bucket"
        path = os.path.join(root, sid + ".json")
        now = time.time()
        os.makedirs(root, exist_ok=True)
        nag.save(path, [["t:toolu_old", now - 70 * 60, 0], ["t:toolu_young", now - 35 * 60, 0]])
        call = {"session_id": sid, "tool_name": "Read", "tool_input": {}}
        assert "70 minutes" in nag.run("pre", call)
        stop_agent(sid, "old")
        assert "35 minutes" in (nag.run("pre", call) or "")


def test_the_stop_snapshot_drops_ended_agents_and_workflows():
    with _temp_nag_root() as root:
        sid = "reconcile"
        nag.run("pre", {"session_id": sid, "tool_name": "Workflow", "tool_use_id": "w1", "tool_input": {}})
        start_agent(sid, "runs")
        nag.run("pre", {"session_id": sid, "tool_name": "SendMessage",
                        "tool_input": {"to": "a05dd22a4f6b1c082"}})
        stop_agent(sid, "workflow-child", call=False)  # a workflow's agent must not clear the workflow
        assert _open(root, sid) == ["wf:w1", "t:toolu_runs", "a05dd22a4f6b1c082"]
        nag.run("stopbg", {"session_id": sid})  # no snapshot: change nothing
        assert len(_open(root, sid)) == 3
        nag.run("stopbg", {"session_id": sid, "background_tasks": [
            {"id": "a1", "type": "subagent", "status": "running"},
            {"id": "wx", "type": "workflow", "status": "running"}]})
        assert _open(root, sid) == ["wf:w1", "t:toolu_runs"]
        nag.run("stopbg", {"session_id": sid, "background_tasks": []})
        assert _open(root, sid) == []


def test_a_failed_agent_is_not_reported_open():
    """2026-12-17: 3 agents failed on a lost network; the hook still said "216 minutes
    (3 dispatches open)". The notice bytes below are the transcript's JSON-escaped form."""
    with _temp_nag_root() as root:
        sid = "failed-agent"
        path = os.path.join(root, sid + ".json")
        now = time.time()
        os.makedirs(root, exist_ok=True)
        nag.save(path, [["t:toolu_failed", now - 216 * 60, 0], ["t:toolu_alive", now - 40 * 60, 0]])
        transcript = os.path.join(root, "t.jsonl")
        notice = ('<task-id>a1</task-id>\\n<tool-use-id>toolu_failed</tool-use-id>\\n'
                  '<output-file>/tmp/a1.output</output-file>\\n<status>failed</status>')
        with open(transcript, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"message": {"content": notice}}) + "\n")
        call = {"session_id": sid, "tool_name": "Read", "tool_input": {}, "transcript_path": transcript}
        said = nag.run("pre", call) or ""
        assert "40 minutes" in said and "216" not in said, said  # known negative + known positive
        assert _open(root, sid) == ["t:toolu_alive"]


def test_an_ended_workflow_is_not_reported_open():
    """2026-12-22: a workflow completed after 4 minutes; in the same long turn the hook still
    reported it at 30 and 60 minutes. A workflow with no end notice must still be reported."""
    with _temp_nag_root() as root:
        sid = "ended-workflow"
        path = os.path.join(root, sid + ".json")
        os.makedirs(root, exist_ok=True)
        transcript = os.path.join(root, "t.jsonl")
        call = {"session_id": sid, "tool_name": "Read", "tool_input": {}, "transcript_path": transcript}
        for status, reported in (("completed", False), ("killed", False), ("running", True)):
            nag.save(path, [["wf:w1", time.time() - 60 * 60, 0]])
            notice = f"<tool-use-id>w1</tool-use-id>\\n<status>{status}</status>"
            with open(transcript, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"message": {"content": notice}}) + "\n")
            assert ("60 minutes" in (nag.run("pre", call) or "")) is reported, status


def test_parallel_agent_starts_keep_every_entry():
    with _temp_nag_root() as root:
        sid = "parallel"
        threads = [threading.Thread(target=start_agent, args=(sid, f"a{i}")) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert len(_open(root, sid)) == 8


def test_subagent_background_start_persists_when_replacing_expired_entry():
    with _temp_nag_root() as root:
        sid = "sub-replace-expired"
        path = os.path.join(root, sid + ".bash.json")
        # Seed one expired entry (> 24h old) and pre-arm the bash first_time marker.
        nag.bg_save(path, {"old-expired": {"t": 1.0, "cmd": "stale job", "bucket": 1}})
        nag.first_time(sid, "bash")

        sub_bash = {"session_id": sid, "agent_id": "agent-1", "tool_name": "Bash",
                    "tool_use_id": "new-live",
                    "tool_input": {"command": "sleep 60", "run_in_background": True}}
        assert nag.run("pre", sub_bash) is None
        stored = nag.bg_load(path)
        assert "old-expired" not in stored, "expired entry remained in ledger"
        assert "new-live" in stored and stored["new-live"]["bucket"] == 0, \
            f"new entry was lost when replacing expired entry: {stored!r}"


def main():
    test_background_bash()
    test_a_long_background_limit_arms_the_reminder_again()
    test_empty_transcript_keeps_the_entry()
    test_nag_tests_restore_env_var()
    test_main_session_dispatch_reminders()
    test_subagent_pre_does_not_consume_dispatch_reminder()
    test_subagent_pre_does_not_consume_background_command_reminder()
    test_subagent_pre_does_not_consume_agent_first_time_marker()
    test_subagent_pre_does_not_consume_bash_first_time_marker()
    test_another_agents_stop_keeps_the_dispatch()
    test_a_resumed_agent_is_counted_again()
    test_a_reminded_agent_that_stops_does_not_mute_the_next()
    test_the_stop_snapshot_drops_ended_agents_and_workflows()
    test_a_failed_agent_is_not_reported_open()
    test_parallel_agent_starts_keep_every_entry()
    test_subagent_background_start_persists_when_replacing_expired_entry()
    print("agent-elapsed-nag self-check: all assertions passed")



def test_the_reminders_ask_for_no_card_in_an_auto_plan_run():
    """2026-12-23: the old text caused a card in an --auto run; the owner had ruled that out."""
    for text in (nag.reminder(60, 1), nag.bg_reminder({"cmd": "x"}, 60)):
        assert "--auto" in text and "send NO card" in text and "Otherwise offer the cut" in text, text


def test_timer_hint_gives_the_clock_and_a_cron_30_minutes_ahead():
    now = time.mktime((2026, 12, 13, 23, 50, 0, 0, 0, -1))
    assert nag.timer_hint(now) == " Now is 23:50; 30 minutes from now is cron '20 0 14 12 *'."


if __name__ == "__main__":
    main()
