"""skill_run_cost: which run a request belongs to, and that nothing counts twice."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_run_cost as src  # noqa: E402

MODEL = "claude-opus-5-6"


def at(minute):
    return f"2026-12-01T10:{minute:02d}:00Z"


def typed(minute, text, **extra):
    return {"type": "user", "timestamp": at(minute), "message": {"content": text}, **extra}


def reply(minute, rid, tool=None, out=1000):
    content = [{"type": "tool_use", "id": f"t-{rid}", "name": tool[0], "input": tool[1]}] if tool else []
    return {"type": "assistant", "timestamp": at(minute), "requestId": rid,
            "message": {"model": MODEL, "content": content, "usage": {"input_tokens": 10, "output_tokens": out}}}


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


@pytest.fixture
def session(tmp_path):
    main = write(tmp_path / "p" / "s1.jsonl", [
        typed(0, "hello"),
        reply(1, "r1"),                                              # before any skill
        typed(2, "<command-name>/alpha</command-name>"),
        reply(3, "r2", ("Bash", {"command": "ls"})),
        reply(3, "r2", ("Bash", {"command": "ls"})),                 # second line of the same request
        typed(4, "<task-notification> done"),                        # a notice does not end the run
        reply(5, "r3", ("Skill", {"skill": "beta"})),                # beta starts here
        reply(6, "r4"),
        typed(7, "thanks"),                                          # the owner ends beta
        reply(8, "r5"),
    ])
    sub = write(tmp_path / "p" / "s1" / "subagents" / "a.jsonl", [typed(3, "do it"), reply(4, "r6")])
    fork = write(tmp_path / "p" / "s2.jsonl", [typed(2, "<command-name>/alpha</command-name>"), reply(3, "r2")])
    return [main, sub, fork]


def test_each_request_lands_in_the_open_run_once(session):
    with open(session[0], "a") as fh:
        fh.write('{"type": "assistant", cut\n')
    runs, total, unreadable = src.runs_of(map(src.scan, session))
    assert unreadable == 1
    one = src.request_usd({"model": MODEL, "usage": {"input_tokens": 10, "output_tokens": 1000}}, "main")
    got = {r["skill"]: r for r in runs}
    assert set(got) == {"alpha", "beta"} and len(runs) == 2          # the fork's copy of r2 adds no run
    assert got["alpha"]["usd"] == pytest.approx(2 * one)             # r2 and the subagent's r6
    assert got["alpha"]["sub"] == pytest.approx(one)
    assert got["beta"]["usd"] == pytest.approx(2 * one)              # r3 and r4, never r5
    assert got["alpha"]["acts"] == 1 and got["beta"]["acts"] == 1
    assert total == pytest.approx(6 * one)


def test_cutoff_and_empty_report(session, capsys):
    runs, total, _ = src.runs_of(map(src.scan, session), cutoff=src.ceb.ts(at(59)))
    assert runs == [] and total == 0
    src.report(runs, total, 14)
    assert "runs=0" in capsys.readouterr().out


@pytest.mark.parametrize("row", [
    typed(1, "x", isMeta=True), typed(1, "x", origin={"kind": "task-notification"}),
    typed(1, [{"type": "tool_result", "content": "x"}]), typed(1, "  "),
])
def test_not_typed_by_the_owner(row):
    assert src.typed_text(row) is None
