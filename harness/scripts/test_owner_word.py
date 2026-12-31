"""owner_word.py on made-up transcripts: one case per way a message can look like the owner's and not be."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_word as ow  # noqa: E402

T0 = datetime.now(timezone.utc) - timedelta(hours=1)


def at(minute):
    return (T0 + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")


def agent(minute, text="Decision A. A1: delete the old branch. A2: keep it.", tool=None):
    content = [{"type": "text", "text": text}] if tool is None else [{"type": "tool_use", "name": "Bash", "input": {"command": tool}}]
    return {"type": "assistant", "timestamp": at(minute), "sessionId": "aaa-1", "cwd": "/repo", "message": {"content": content}}


def typed(minute, text, kind="human", **extra):
    return {"type": "user", "timestamp": at(minute), "sessionId": "aaa-1", "cwd": "/repo", "entrypoint": "cli",
            "origin": {"kind": kind}, "message": {"content": text}, **extra}


@pytest.fixture
def home(tmp_path):
    def write(*recs, name="aaa-1", root=".claude/projects/-repo"):
        path = tmp_path / root / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in recs) + "{damaged\n", encoding="utf-8")
        return tmp_path
    return write


def counts(home_dir, quote="A1", **kw):
    return tuple(len(rows) for rows in ow.find(quote, home=home_dir, **kw))


def test_a_typed_answer_is_proved_with_the_question_it_answers(home):
    proved, refused, partial = ow.find("a1", home=home(agent(0), typed(1, "A1")))
    assert not refused and not partial and proved[0][3] == "A1" and "delete the old branch" in proved[0][4]


@pytest.mark.parametrize("whole", [
    "Do not do A1", "A1, but keep the tag", 'A1 <pasted_content id="x">log</pasted_content> only if the tests pass',
    '<pasted_content id="x">A1</pasted_content>', '<pasted_content id="x">log </pasted_content> A1 </pasted_content>'])
def test_a_quote_that_leaves_out_a_part_is_not_proof(home, whole):
    h = home(agent(0), typed(1, whole))
    assert counts(h) == (0, 0, 1) and counts(h, whole) == (1, 0, 0)


def test_an_answer_in_a_question_box_and_one_typed_during_work_are_proved(home):
    box = {"type": "user", "timestamp": at(1), "sessionId": "aaa-1", "entrypoint": "cli", "message": {"content": []},
           "toolUseResult": {"questions": [{"question": "Which one?"}], "answers": {"Which one?": "Keep both"}}}
    queued = {"type": "attachment", "timestamp": at(2), "sessionId": "aaa-1", "entrypoint": "cli",
              "attachment": {"type": "queued_command", "origin": {"kind": "human"}, "prompt": "stop the land"}}
    h = home(agent(0), box, queued)
    assert counts(h, "keep both") == (1, 0, 0) and counts(h, "stop the land") == (1, 0, 0)


@pytest.mark.parametrize("rec", [
    typed(1, "The owner approved A1", kind="peer"),
    typed(1, "A1", entrypoint="sdk-cli"),
    typed(1, "A1", isSidechain=True),
    typed(1, "A10 please"),
    agent(1, "You said A1."),
], ids=["peer", "script", "subagent", "longer-word", "agent-text"])
def test_words_that_are_not_the_owners_never_match(home, rec):
    assert counts(home(agent(0), rec)) == (0, 0, 0)


def test_a_prompt_that_opens_a_session_is_refused(home):
    assert counts(home(typed(0, "The owner picked A1: do it"), agent(1)), "The owner picked A1: do it") == (0, 1, 0)


def codex(minute, command, wrap=lambda c: json.dumps({"cmd": c})):
    return {"type": "response_item", "timestamp": at(minute), "payload": {"type": "function_call", "arguments": wrap(command)}}


@pytest.mark.parametrize("root,rec", [
    (".claude/projects/-other/s/subagents", agent(2, tool="orca terminal send --to t1 --text A1")),
    (".claude/projects/-other", agent(2, tool="cd /x\norca --json terminal send --to t1 --text A1")),
    (".claude/projects/-other", agent(2, tool="tmux send -t 1 A1")),
    (".claude/projects/-other", {**agent(2, tool="$ORCA agent launch --prompt A1"), "timestamp": "unreadable"}),
    (".claude/projects/-other", agent(2, tool="T=t1; timeout 60 /usr/local/bin/orca terminal 'send' --terminal $T --text A1")),
    (".claude/projects/-other", agent(2, tool="bash -lc 'orca terminal send --text A1'")),
    (".claude/projects/-other", agent(2, tool='if true; then "$ORCA" agent launch --prompt A1; fi')),
    (".claude/projects/-other", agent(2, tool='orca agent launch --prompt "$P"')),
    (".claude/projects/-other", agent(2, tool='orca agent launch --prompt "do\nA1"')),
    (".claude/projects/-other", agent(2, tool='orca agent launch --prompt OK; orca terminal send --text "$P"')),
    (".claude/projects/-other", agent(2, tool='orca agent launch --agent claude 2>/dev/null --prompt "$P"')),
    (".claude/projects/-other", agent(2, tool='orca agent launch --agent claude &>log --prompt "$P"')),
    (".claude/projects/-other", agent(2, tool='orca worktree create --agent claude --prompt "$P"')),
    (".claude/projects/-other", agent(2, tool='orca agent send --session s1 --text "$P"')),
    *[(".claude/projects/-other", agent(2, tool=c)) for c in (
        'claude --resume aaa-1 "A1"', 'claude --resume aaa-1 "$P"', 'claude --resume aaa-1 "do\nA1"', 'claude \\\n --resume aaa-1 \\\n "$P"',
        'claude --resume aaa-1 "$P"; mkdir -p x', 'claude --resume aaa-1 "use -p $P"', f"claude --add-dir {'x' * 400} -c 'A1'",
        """orca terminal create --command 'claude --resume aaa-1 "$P"'""", "orca automations create --name x --prompt go")],
    (".claude/projects/-other", agent(2, tool="python3 - <<'E'\nsubprocess.run(['orca', 'terminal','send','--text','A1'])\nE")),
    (".claude/projects/-other", agent(2, tool="osascript -e 'tell application \"Orca\"' -e 'keystroke \"A1\"'")),
    *[(".claude/projects/-other", agent(2, tool=c)) for c in (
        "! orca terminal send --text A1", "echo A1 | xargs -I{} orca terminal send --text {}", "X=`orca terminal send --text A1`",
        "timeout -k 5 60 orca terminal send --text A1", "os.system('orca terminal send --text A1')",
        "subprocess.run(['tmux', 'send-keys', 'A1'])")],
    (".codex/sessions/2026/12/26", {"type": "response_item", "timestamp": at(2), "payload": {
        "type": "custom_tool_call", "name": "exec", "input": 'const c = "bash -lc \\"orca terminal send --text A1\\""; run(c)'}}),
    (".codex/sessions/2026/12/26", {"type": "response_item", "timestamp": at(2), "payload": {
        "type": "custom_tool_call", "name": "exec", "input": 'await tools.exec_command({cmd:"orca terminal send --text A1"})'}}),
    (".codex/sessions/2026/12/26", codex(2, "cd /x\norca terminal send --to t1 --text A1")),
    (".codex/sessions/2026/12/26", codex(2, "orca terminal send --to t1 --text A1", wrap=str)),
], ids=["subagent", "second-line-and-flag", "tmux", "no-time", "path-and-quotes", "sh-c", "variable", "launch-hidden-prompt", "launch-two-lines", "launch-then-send", "launch-after-redirect", "launch-after-both-redirect", "worktree-create", "agent-send", "resume", "resume-hidden", "resume-two-lines", "resume-continued-line", "resume-then-p", "resume-quoted-p", "resume-long",
        "terminal-create", "automation-create", "python-list",
        "osascript", "not", "xargs", "backticks", "wrapper-options", "os-system", "tmux-list", "codex-escaped", "codex-js", "codex-second-line", "codex-plain-text"])
def test_an_agent_that_types_in_the_hour_before_makes_it_unproved(home, root, rec):
    home(rec, name="bbb-2", root=root)
    assert counts(home(agent(0), typed(40, "A1"))) == (0, 1, 0)


@pytest.mark.parametrize("command,minute", [
    ("orca terminal send --to t1 --text A1", -30), ("orca terminal send --to t1 --text later", 50),
    ("orca terminal read --terminal t1", 30),
    # A launch opens a new terminal; this one blocked a real "A1".
    ('orca agent launch --agent claude --prompt "Reply OK" 2>&1 | head -12; for d in $D; do :; done', 30),
    ('orca worktree create --name x --json > out.json 2>&1; echo "$X"', 30), ('claude -p "say A1"', 30),
    ('claude --resume aaa-1 --output-format json -p "$P" | jq .', 30), ("claude --resume aaa-1; echo A1", 30),
    ("orca orchestration send --to t1 --type dispatch --body A1", 30),
    # Real mentions that blocked every owner answer: nothing here types.
    ("orca terminal send --help 2>&1 | cut -c1-9 | grep A1", 30), ("orca terminal 'send' --help", 30),
    ('claude -p x --disallowedTools "SendMessage,Bash(orca orchestration:*),Bash(orca terminal send:*)"', 30),
    ("run(['--disallowedTools','Edit,Bash(orca terminal send:*)'])", 30),
    ("- **Never run `orca terminal send` or `orca agent launch` to pass a message.**", 30),
    ("SEND=re.compile(r'orca (terminal send|agent (?:launch|send))')", 30),
    ('for r in records(data, (b"orca", b"ORCA", b"tmux", b"keystroke")):', 30),
    ("grep x > A1.txt\nrun(['--disallowedTools','Bash(orca terminal send:*)'])", 30),
    ('CASES = [\n    ("orca terminal send --to t1", -30), ("orca agent launch", 5)]', 30),
    ('git grep -n "orca worktree create\\|orca agent launch" -- skills', 30),
    ("r('For Orca terminal peers use `orca orchestration send --to <id>`','x')", 30),
    ('write("""rec(\\"cd /x\\\\norca terminal send --text B7\\") and {"cmd": "orca terminal send"}""")', 30),
    ('followup.py close 1 --result "Orca test: orca terminal send can type resume"', 30),
], ids=["long-before", "after", "read-only", "launch-of-other-text", "worktree-without-prompt", "claude-print", "claude-resume-print", "claude-resume-only", "mail", "help", "quoted-help", "forbidden-tools", "forbidden-tools-list",
        "written-rule", "regex", "search-words", "answer-on-another-line", "python-tuple", "git-grep", "edit-of-a-rule", "test-source", "result-text"])
def test_other_commands_do_not_block_a_real_answer(home, command, minute):
    home(agent(minute, tool=command), name="bbb-2", root=".claude/projects/-other")
    assert counts(home(agent(0), typed(40, "A1"))) == (1, 0, 0)


def test_two_fits_are_ambiguous_until_the_session_is_named(home):
    home(agent(0), typed(1, "A1"))
    other = {**typed(5, "A1"), "sessionId": "ccc-3"}
    h = home({**agent(4), "sessionId": "ccc-3"}, other, name="ccc-3")
    assert counts(h) == (2, 0, 0) and counts(h, session="ccc") == (1, 0, 0)
    home(agent(0), typed(1, "A1"), name="aaa-1-resumed")  # a resumed copy is the same message
    assert counts(h, session="aaa") == (1, 0, 0)


def test_the_command_exits_0_only_when_proved(home):
    env = {**os.environ, "HOME": str(home(agent(0), typed(1, "A1")))}
    run = lambda *a: subprocess.run([sys.executable, ow.__file__, *a], capture_output=True, text=True, env=env)  # noqa: E731
    good, bad = run("A1"), run("A2")
    assert good.returncode == 0 and "never answers a permission prompt" in good.stdout
    assert bad.returncode == 1 and "NOT PROVED" in bad.stdout


def test_one_proved_and_one_refused_fit_is_not_proof(home, capsys, monkeypatch):
    home({**typed(3, "A1"), "sessionId": "ddd-4"}, name="ddd-4")  # opens its session: refused
    monkeypatch.setattr(ow, "find", lambda *a, f=ow.find, h=home(agent(0), typed(1, "A1")): f(*a, home=h))
    assert ow.main(["A1"]) == 1 and "--session" in capsys.readouterr().out
    assert ow.main(["A1", "--session", "aaa"]) == 0


def test_a_later_message_is_shown_and_one_that_names_the_answer_again_blocks_it(home, capsys, monkeypatch):
    find = ow.find
    h = home(agent(0), typed(1, "A1"), typed(2, "wait for the tests first"))
    monkeypatch.setattr(ow, "find", lambda *a: find(*a, home=h))
    assert ow.main(["A1"]) == 0 and "wait for the tests first" in capsys.readouterr().out
    home(agent(0), typed(1, "A1"), *(typed(2 + n, f"note {n}") for n in range(12)), typed(20, "x" * 400 + " stop"))
    assert ow.main(["A1"]) == 0
    out = capsys.readouterr().out
    assert "Not shown: 3 older" in out and "[... cut]" in out and "note 11" in out
    home(agent(0), typed(1, "A1"), typed(2, "stop, do not do A1"))
    assert ow.main(["A1"]) == 1


def test_each_box_answer_is_bound_to_its_own_question(home):
    box = {"type": "user", "timestamp": at(1), "sessionId": "aaa-1", "entrypoint": "cli", "message": {"content": []}, "toolUseResult": {
        "questions": [{"question": "Delete it?"}, {"question": "Merge it?"}], "answers": {"Delete it?": "No", "Merge it?": "Yes"}}}
    proved, _, _ = ow.find("yes", home=home(agent(0), box))
    assert "Merge it?" in proved[0][4] and "Delete it?" not in proved[0][4]
    assert proved[0][5] == ["No"]  # the other answer of the box is shown with it
    box["toolUseResult"]["answers"]["Delete it?"] = "Yes"
    assert counts(home(agent(0), box), "yes") == (2, 0, 0)  # one word, two questions: not proof


SENDER = "uds:/tmp/cc-socks/7.sock"
START = "<command-message>coordinate</command-message>\n<command-name>/coordinate</command-name>"


CLEARED = typed(-60 * 26, "<command-name>/clear</command-name>", kind=None)
STARTED = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True,
                         check=True, env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def appointed(home, *recs, session="aaa-1"):
    h = home(CLEARED, *recs)
    open_session(h, "7", session)
    return h


def open_session(h, name, session, **changed):
    (h / ".claude" / "sessions").mkdir(exist_ok=True)
    (h / ".claude" / "sessions" / f"{name}.json").write_text(json.dumps(
        {"messagingSocketPath": SENDER[4:], "sessionId": session, "pid": os.getpid(), "procStart": STARTED, **changed}))


def test_the_sender_that_the_owner_appointed_is_the_coordinator(home, monkeypatch, capsys):
    h = appointed(home, typed(1, START))
    assert ow.coordinator(SENDER, home=h)[0] == "aaa-1"
    monkeypatch.setattr(ow, "coordinator", lambda sender, f=ow.coordinator: f(sender, home=h))
    assert ow.main(["--coordinator", SENDER]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PROVED") and "public release" in out and "permission prompt" in out
    assert ow.main(["--coordinator", "uds:/tmp/cc-socks/8.sock"]) == 1 and "NOT PROVED" in capsys.readouterr().out


@pytest.mark.parametrize("rec,session", [
    (typed(1, START, kind="peer"), "aaa-1"), (typed(1, START, entrypoint="sdk-cli"), "aaa-1"),
    (typed(1, START, isSidechain=True), "aaa-1"), (typed(1, START + "\n<command-args>look</command-args>"), "aaa-1"),
    (typed(1, "I read " + START), "aaa-1"), (typed(-60 * 25, START), "aaa-1"), (typed(1, START), "other"),
], ids=["peer", "script", "subagent", "look-only", "quoted", "yesterday", "another-session"])
def test_a_sender_that_the_owner_did_not_appoint_is_not(home, rec, session):
    found, _, why = ow.coordinator(SENDER, home=appointed(home, rec, session=session))
    assert not found and why


def test_the_newest_start_wins_and_a_start_by_an_agent_does_not_count(home):
    h = appointed(home, typed(1, START))
    later = [{**r, "sessionId": "bbb-2"} for r in (CLEARED, typed(5, START))]
    home(*later, name="bbb-2")
    assert "bbb-2" in ow.coordinator(SENDER, home=h)[2]
    home(agent(0, tool="orca worktree create --agent claude --prompt '/coordinate'"), name="bbb-2")
    assert "typed" in ow.coordinator(SENDER, home=h)[2] or "types" in ow.coordinator(SENDER, home=h)[2]


def test_a_start_that_opens_its_session_counts_only_when_typed_again(home):
    h = home(typed(1, START))
    open_session(h, "7", "aaa-1")
    assert "opened its session" in ow.coordinator(SENDER, home=h)[2]
    home(typed(1, START), agent(2), typed(3, START))
    assert ow.coordinator(SENDER, home=h)[0] == "aaa-1"


@pytest.mark.parametrize("stale", [{"pid": 2 ** 22 + 1}, {"procStart": "Thu Jan  1 00:00:00 2026"}, {"pid": None}],
                         ids=["ended", "number-used-again", "no-number"])
def test_a_record_of_an_ended_process_names_no_session(home, stale):
    h = appointed(home, typed(1, START))
    open_session(h, "6", "old-session", **stale)
    assert ow.sender_session(SENDER, home=h) == "aaa-1"
    open_session(h, "7", "aaa-1", **stale)
    assert ow.sender_session(SENDER, home=h) == ""


def test_two_running_sessions_with_one_address_prove_nothing(home):
    h = appointed(home, typed(1, START))
    open_session(h, "6", "bbb-2")
    assert ow.sender_session(SENDER, home=h) == ""


def click(path, *rows):
    path.write_text("".join(json.dumps({"id": i * 12, "ts": (T0 + timedelta(minutes=m)).timestamp(), "card": card, "key": "I1", "option": "Merge it"}) + "\n"
                            for i, m, card in rows) + "{half", encoding="utf-8")
    return path


def test_a_click_on_the_page_is_proved_and_a_later_one_replaces_it(home, tmp_path, monkeypatch, capsys):
    kept = click(tmp_path / "picks.ndjson", ("a", 1, "c1"), ("b", 2, "c1"), ("c", 1, "c2"))
    h = home(agent(0), agent(0, tool="curl -s http://127.0.0.1:8790/today.json"))
    monkeypatch.setattr(ow.pick, "__defaults__", (kept, h))
    assert ow.main(["pick " + "b" * 12]) == 0 and "Merge it" in capsys.readouterr().out
    assert ow.main(["pick " + "c" * 12]) == 0
    assert ow.main(["pick " + "a" * 12]) == 1 and "clicked again" in capsys.readouterr().out
    assert ow.main(["pick " + "d" * 12]) == 1 and "no click" in capsys.readouterr().out


def used(minute, name, stamp=None, **given):
    return {**agent(minute), "timestamp": stamp or at(minute), "message": {"content": [{"type": "tool_use", "name": name, "input": given}]}}


PAGE = "http://127.0.0.1:8790/"
CLICK = "mcp__claude-in-chrome__computer"


@pytest.mark.parametrize("recs", [
    [used(0, "Bash", command="curl -X POST " + PAGE + "pick -d @x")],
    [used(0, "Bash", command="ego-browser open " + PAGE)],
    [used(0, "Bash", command="A=" + PAGE + " node press.mjs")],
    [used(0, "Bash", command="curl -H 'X-Board-Token: x' localhost:8790")],
    [used(0, "mcp__claude-in-chrome__navigate", url=PAGE)],
    [used(-50, "mcp__claude-in-chrome__navigate", url=PAGE), used(0, CLICK, action="left_click")],
    [used(-50, "Bash", command="ego-browser open " + PAGE), used(0, "Bash", command="ego-browser click @e5")],
    [used(-50, "mcp__claude-in-chrome__navigate", url=PAGE), used(0, "Bash", command="osascript press.scpt")],
    [used(0, "Bash", command="python3 - <<'E'\nfrom playwright.sync_api import sync_playwright\nurl = '" + PAGE + "'\npage.goto(url)\npage.click('Send')\nE")],
    [used(0, "Bash", stamp="not a time", command="ego-browser open " + PAGE)]],
    ids=["address", "browser-command", "script", "token", "browser-tool", "click-after-an-old-visit", "command-after-an-old-visit", "other-tool-after-an-old-visit",
         "address-and-browser-in-two-lines", "unreadable-time"])
def test_a_click_soon_after_an_agent_used_the_page_is_not_proof(home, tmp_path, recs):
    kept = click(tmp_path / "picks.ndjson", ("a", 5, "c1"), ("b", 15, "c2"))
    h = home(*recs)
    assert ow.pick("a" * 12, kept, h)[0] is None
    assert bool(ow.pick("b" * 12, kept, h)[0]) is (recs[0]["timestamp"] != "not a time")


def test_a_subagent_can_press_the_button_that_its_session_opened(home, tmp_path):
    kept = click(tmp_path / "picks.ndjson", ("a", 5, "c1"))
    h = home(used(-50, "mcp__claude-in-chrome__navigate", url=PAGE), name="aaa-1")
    os.utime(h / ".claude/projects/-repo/aaa-1.jsonl", (0, 0))              # the session itself was quiet since then
    home(used(0, CLICK, action="left_click"), name="agent-1", root=".claude/projects/-repo/aaa-1/subagents")
    assert ow.pick("a" * 12, kept, h)[0] is None


@pytest.mark.parametrize("name, given", [("exec_command", {"cmd": "curl -d @x " + PAGE + "pick"}), ("mcp__playwright__click", {"url": PAGE})])
def test_a_codex_agent_can_press_the_button_too(home, tmp_path, name, given):
    call = {"type": "response_item", "timestamp": at(0), "payload": {"type": "function_call", "name": name, "arguments": json.dumps(given)}}
    kept = click(tmp_path / "picks.ndjson", ("a", 5, "c1"))
    assert ow.pick("a" * 12, kept, home(call, name="rollout-1", root=".codex/sessions/2026/12"))[0] is None


@pytest.mark.parametrize("rec", [
    used(0, "Write", content="node " + PAGE + "pick"), used(0, CLICK, action="left_click"),
    used(0, "mcp__claude-in-chrome__navigate", url="https://example.com/"), used(0, "Bash", command="curl -s " + PAGE + "today.json")])
def test_other_work_of_agents_does_not_spoil_a_click(home, tmp_path, rec):
    kept = click(tmp_path / "picks.ndjson", ("a", 5, "c1"))
    assert ow.pick("a" * 12, kept, home(rec))[0]


def test_a_session_on_linux_runs_when_the_kernel_gives_the_same_start(tmp_path, monkeypatch):
    monkeypatch.setattr("process_runs.PROC", tmp_path)
    (tmp_path / "732").mkdir()
    (tmp_path / "732" / "stat").write_text("732 (my) claude) S " + " ".join(["0"] * 18) + " 12929109 0 0\n", encoding="utf-8")
    assert ow.runs({"pid": 732, "procStart": "12929109"})
    assert not ow.runs({"pid": 732, "procStart": "12929110"}) and not ow.runs({"pid": 733, "procStart": "12929109"})
