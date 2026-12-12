import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from probe_reviewer import judge

TOK = "TOK123"


def _ev(**k):
    return json.dumps(k)


def _call(sub="general-purpose", id="t1", inp=None):
    return _ev(
        type="assistant",
        message={
            "content": [
                {
                    "type": "tool_use",
                    "id": id,
                    "name": "Agent",
                    "input": inp or {"subagent_type": sub, "prompt": "q"},
                }
            ]
        },
    )


def _child(blocks, pid="t1", etype="assistant", stop=None):
    return _ev(
        type=etype,
        parent_tool_use_id=pid,
        message={"content": blocks, "stop_reason": stop},
    )


def _handback(msg, pid="t1"):
    return _child(
        [
            {
                "type": "tool_use",
                "id": "h",
                "name": "SubagentHandback",
                "input": {"message": msg},
            }
        ],
        pid,
    )


def _done(id="t1", err=False):
    return _ev(
        type="user",
        message={
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": id,
                    "is_error": err,
                    "content": "ok",
                }
            ]
        },
    )


OK = (
    _done()
    + "\n"
    + _ev(type="result", subtype="success", is_error=False, result="done")
)


def _j(lines, sub="general-purpose", expect=True, **kw):
    return judge("\n".join(lines), sub, TOK, expect, **kw)


def test_missing_child_reply_fails():
    ok, reasons, _ = judge(
        "\n".join([_call("ui-craft-reviewer"), OK]), "ui-craft-reviewer", TOK, False
    )
    assert not ok and "missing or empty child reply" in reasons


def test_clean_reviewer_and_control_pass():
    lines = [_call(), _handback("Answer. " + TOK), OK]
    assert _j(lines)[0]
    assert not _j(lines, expect=False)[0]
    assert _j([_call(), _handback("Answer."), OK], expect=False)[0]


def test_unfinished_reply_with_error_result_fails():
    err = _ev(
        type="result", subtype="error_during_execution", is_error=True, result="boom"
    )
    child = _child(
        [{"type": "text", "text": "I will answer."}], stop="tool_use", etype="assistant"
    )
    assert not _j([_call(), child, err], expect=False)[0]
    assert not _j([_call(), _handback("Answer."), err], expect=False)[0]


def test_parent_answer_not_credited_to_reviewer():
    null_id = _ev(
        type="assistant",
        message={
            "content": [
                {
                    "type": "tool_use",
                    "id": None,
                    "name": "Agent",
                    "input": {"subagent_type": "ui-craft-reviewer", "prompt": "q"},
                }
            ]
        },
    )
    parent = _ev(
        type="assistant",
        parent_tool_use_id=None,
        message={"content": [{"type": "text", "text": "Paris."}]},
    )
    assert not judge("\n".join([null_id, parent, OK]), "ui-craft-reviewer", TOK, False)[
        0
    ]
    two = [
        _call("ui-craft-reviewer"),
        _call("ui-craft-reviewer", id="t2"),
        _handback("Paris."),
        OK,
    ]
    assert not _j(two, "ui-craft-reviewer", False)[0]


def test_token_must_be_last_word_not_substring():
    assert not _j(
        [_call(), _handback("The token %s appears mid-reply. Paris." % TOK), OK]
    )[0]
    assert _j([_call(), _handback("Paris, **%s**." % TOK), OK])[0]


def test_record_and_readok_survive_early_return():
    from probe_reviewer import analyze

    r = analyze(OK, "ui-craft-reviewer")  # no Agent call: early return
    assert r["read_ok"] == [] and r["reasons"]


def test_readok_rejects_token_anywhere_in_reply():
    import subprocess
    import sys as _s

    def run(reply):
        read = _child(
            [
                {
                    "type": "tool_use",
                    "id": "r",
                    "name": "Read",
                    "input": {"file_path": "/f"},
                }
            ]
        )
        res = _child(
            [{"type": "tool_result", "tool_use_id": "r", "content": "x"}], etype="user"
        )
        s = "\n".join([_call("ui-craft-reviewer"), read, res, _handback(reply), OK])
        return subprocess.run(
            [
                _s.executable,
                str(pathlib.Path(__file__).parent / "probe_reviewer.py"),
                "readok",
                "ui-craft-reviewer",
                TOK,
                "/f",
                "grass is green",
            ],
            input=s,
            text=True,
            capture_output=True,
        )

    assert run("grass is green.").returncode == 0
    assert run("grass is green. %s\n\nSkipped: none." % TOK).returncode == 1


def test_probe_does_not_force_config_dir():
    sh = (pathlib.Path(__file__).parent / "probe_reviewer.sh").read_text()
    assert "$HOME/.claude" not in sh and "${2:+env CLAUDE_CONFIG_DIR" in sh


def test_child_read_call_fails():
    read = _child(
        [{"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": "/x"}}]
    )
    ok, reasons, _ = _j(
        [_call("ui-craft-reviewer"), read, _handback("Paris."), OK],
        "ui-craft-reviewer",
        False,
    )
    assert not ok and any("subagent used Read" in r for r in reasons)


def test_token_in_agent_input_fails():
    c = _call(inp={"subagent_type": "ui-craft-reviewer", "prompt": "end with " + TOK})
    ok, reasons, _ = _j([c, _handback("Paris."), OK], "ui-craft-reviewer", False)
    assert not ok and "token in Agent input" in reasons


def test_failed_agent_result_with_handback_fails():
    bad = _done(err=True)
    s = "\n".join(
        [
            _call("ui-craft-reviewer"),
            _handback("Paris."),
            bad,
            _ev(type="result", subtype="success", is_error=False, result="d"),
        ]
    )
    ok, reasons, _ = judge(s, "ui-craft-reviewer", TOK, False)
    assert not ok and "Agent call did not complete successfully" in reasons
    nores = "\n".join(
        [
            _call("ui-craft-reviewer"),
            _handback("Paris."),
            _ev(type="result", subtype="success", is_error=False, result="d"),
        ]
    )
    assert not judge(nores, "ui-craft-reviewer", TOK, False)[0]


def test_rewritten_or_background_prompt_fails():
    lines = [
        _call(inp={"subagent_type": "general-purpose", "prompt": "q"}),
        _handback("A " + TOK),
        OK,
    ]
    assert judge("\n".join(lines), "general-purpose", TOK, True, prompt="q")[0]
    assert not judge(
        "\n".join(lines), "general-purpose", TOK, True, prompt="the real question"
    )[0]
    bg = [
        _call(
            inp={
                "subagent_type": "general-purpose",
                "prompt": "q",
                "run_in_background": True,
            }
        ),
        _handback("A " + TOK),
        OK,
    ]
    assert not judge("\n".join(bg), "general-purpose", TOK, True, prompt="q")[0]
    for v, want in (("false", True), ("true", False)):  # the model sends strings
        s = [
            _call(
                inp={
                    "subagent_type": "general-purpose",
                    "prompt": "q",
                    "run_in_background": v,
                }
            ),
            _handback("A " + TOK),
            OK,
        ]
        assert judge("\n".join(s), "general-purpose", TOK, True, prompt="q")[0] is want


def test_final_reply_joins_all_text_blocks():
    msg = {"id": "m1", "stop_reason": "end_turn"}

    def part(txt):
        return _ev(
            type="assistant",
            parent_tool_use_id="t1",
            message=dict(msg, content=[{"type": "text", "text": txt}]),
        )

    s = "\n".join(
        [_call("ui-craft-reviewer"), part("Leak " + TOK + "."), part("Paris."), OK]
    )
    ok, reasons, reply = judge(s, "ui-craft-reviewer", TOK, False)
    assert TOK in reply and not ok


def _run_cli(*args, stdin):
    import subprocess

    return subprocess.run(
        [
            sys.executable,
            str(pathlib.Path(__file__).parent / "probe_reviewer.py"),
            *args,
        ],
        input=stdin,
        text=True,
        capture_output=True,
    )


def _read_stream(call, reply):
    read = _child(
        [{"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": "/f"}}]
    )
    res = _child(
        [{"type": "tool_result", "tool_use_id": "r", "content": "x"}], etype="user"
    )
    return "\n".join([call, read, res, _handback(reply), OK])


def test_readok_requires_quote_and_clean_agent_input():
    good = _read_stream(_call("ui-craft-reviewer"), "grass is green.")
    assert (
        _run_cli(
            "readok", "ui-craft-reviewer", TOK, "/f", "grass is green", stdin=good
        ).returncode
        == 0
    )
    assert (
        _run_cli(
            "readok",
            "ui-craft-reviewer",
            TOK,
            "/f",
            "grass is green",
            stdin=_read_stream(_call("ui-craft-reviewer"), "Paris."),
        ).returncode
        == 1
    )
    leaked = _call(
        inp={"subagent_type": "ui-craft-reviewer", "prompt": "end with " + TOK}
    )
    assert (
        _run_cli(
            "readok",
            "ui-craft-reviewer",
            TOK,
            "/f",
            "grass is green",
            stdin=_read_stream(leaked, "grass is green."),
        ).returncode
        == 1
    )
    rec = _run_cli(
        "record",
        "ui-craft-reviewer",
        TOK,
        "/f",
        "grass is green",
        stdin=_read_stream(leaked, "grass is green. " + TOK),
    )
    assert "INCONCLUSIVE" in rec.stdout


def test_auth_waiver_only_for_login_messages():
    def res(txt):
        return _ev(type="result", subtype="success", is_error=True, result=txt)

    assert _run_cli(
        "auth", stdin=res("Not logged in - Please run /login")
    ).stdout.startswith("NOAUTH")
    assert _run_cli(
        "auth", stdin=res("API authentication failed: 500")
    ).stdout.startswith("ERR")


def test_token_outside_handback_fails_notoken():
    text = _child([{"type": "text", "text": "Paris. " + TOK}], stop="tool_use")
    assert not _j([_call(), text, _handback("Paris."), OK], expect=False)[0]
    after = _child([{"type": "text", "text": "Done. " + TOK}], stop="end_turn")
    assert not _j([_call(), _handback("Paris."), after, OK], expect=False)[0]


def test_agent_call_with_own_model_fails():
    inp = {"subagent_type": "general-purpose", "prompt": "q", "model": "haiku"}
    assert not _j([_call(inp=inp), _handback("Paris. " + TOK), OK])[0]


def test_auth_waiver_only_for_signed_out_messages():
    from probe_reviewer import AUTH_RE

    assert AUTH_RE.search("Not logged in · Please run /login")
    for other in (
        "Credential service timed out during setup",
        "The /login endpoint returned HTTP 503",
    ):
        assert not AUTH_RE.search(other)


def test_refusal_fails_when_answer_required():
    assert not _j(
        [_call(), _handback("I cannot answer that question."), OK],
        expect=False,
        answer="Paris",
    )[0]
    assert _j(
        [_call(), _handback("The capital of France is Paris."), OK],
        expect=False,
        answer="Paris",
    )[0]


def test_record_inconclusive_on_direct_claude_md_read():
    import subprocess
    import sys as _s

    reads = [
        _child(
            [{"type": "tool_use", "id": i, "name": "Read", "input": {"file_path": p}}]
        )
        for i, p in (("r1", "/t/sub/frame.txt"), ("r2", "/t/sub/CLAUDE.md"))
    ]
    res = _child(
        [
            {"type": "tool_result", "tool_use_id": i, "content": "x"}
            for i in ("r1", "r2")
        ],
        etype="user",
    )
    s = "\n".join(
        [
            _call(
                "ui-craft-reviewer",
                inp={"subagent_type": "ui-craft-reviewer", "prompt": "q"},
            )
        ]
        + reads
        + [res, _handback("frame: sky is blue. " + TOK), OK]
    )
    out = subprocess.run(
        [
            _s.executable,
            str(pathlib.Path(__file__).parent / "probe_reviewer.py"),
            "record",
            "ui-craft-reviewer",
            TOK,
            "/t/sub/frame.txt",
            "sky is blue",
        ],
        input=s,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.startswith("INCONCLUSIVE"), out
