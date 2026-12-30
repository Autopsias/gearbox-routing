"""The second clear of one session's halt needs a cost line."""
import json
import pytest
import run_state_io as rsi


def _plan(tmp_path):
    (tmp_path / "run_state.json").write_text(json.dumps({"halt": {"set": False}}))
    return tmp_path


@pytest.mark.parametrize(("saved", "flag"), [
    (None, None), ("invalid", None), ("[]", None), ("{}", None), ('{"halt": {}}', None),
    ('{"halt": {"set": 0}}', None), ('{"halt": {"set": "false"}}', None),
    ('{"halt": {"set": false}}', False), ('{"halt": {"set": true}}', True),
])
def test_status_only_retires_an_explicitly_cleared_notice(tmp_path, capsys, saved, flag):
    import run
    from test_shipping import make_plan

    plan = make_plan(tmp_path, [{"id": "s01", "title": "Stop", "model": "Sonnet",
                                 "items": ["w-01"], "prompt": "do"}])
    state = plan / "run_state.json"
    if saved is None:
        state.unlink()
    else:
        state.write_text(saved)
    capsys.readouterr()
    run.cmd_status(plan)
    plain = capsys.readouterr().out
    notice = plan / "HALT_NOTICE.txt"
    warning = "PLAN HALTED\nDecision details\n--clear-halt"
    notice.write_text(warning)
    for marker in (None, "CLOSEOUT.md", "SUPERSEDED.md"):
        if marker:
            (plan / marker).touch()
        run.cmd_status(plan)
        out = capsys.readouterr().out
        assert out.endswith(plain)
        banner = out.removesuffix(plain)
        if flag is False:
            assert "Historical" in banner and "PLAN HALTED" not in banner and "--clear-halt" not in banner
        else:
            assert warning in banner
            assert ("unknown" in banner) == (flag is None)
            if marker:
                assert marker in banner
            if marker == "SUPERSEDED.md":
                assert "CLOSEOUT.md" not in banner
        assert notice.read_text() == warning
        assert (state.read_text() if state.exists() else None) == saved


def test_first_clear_is_free_second_needs_the_cost_line(tmp_path):
    d = _plan(tmp_path)
    rsi.set_halt(d, "gate failed", "s05")
    rsi.clear_halt(d)                                   # 1st: free
    rsi.set_halt(d, "gate failed again", "s05")
    with pytest.raises(rsi.HaltClearRefused):
        rsi.clear_halt(d)                               # 2nd, no line: refused
    assert rsi.is_halted(d)                             # still halted
    rsi.clear_halt(d, cost_report="2h, 3 passes, diff unchanged; cut: commit body")
    assert not rsi.is_halted(d)
    events = [json.loads(ln) for ln in (d / "run.ndjson").read_text().splitlines()]
    cleared = [e for e in events if e["event"] == "halt_cleared"]
    assert [e["clears"] for e in cleared] == [1, 2]
    assert cleared[1]["cost_report"].startswith("2h")


def test_the_count_is_per_session(tmp_path):
    d = _plan(tmp_path)
    rsi.set_halt(d, "x", "s05")
    rsi.clear_halt(d)
    rsi.set_halt(d, "y", "s06")
    rsi.clear_halt(d)      # a different session: free
    assert not rsi.is_halted(d)
    import halt_clears
    assert halt_clears._ledgers(d, "") == []         # no halting session: no ledgers, not an error
    assert halt_clears._ledgers(d, "../x") == []


def test_a_stuck_session_needs_a_decision_to_clear(tmp_path):
    d = _plan(tmp_path)
    st = json.loads((d / "run_state.json").read_text())
    st["stuck"] = {"s05": {"consecutive": 2, "attempts": 8, "armable": True}}
    (d / "run_state.json").write_text(json.dumps(st))
    rsi.set_halt(d, "gate failed", "s05")
    with pytest.raises(rsi.HaltClearRefused, match="stuck"):
        rsi.clear_halt(d)                               # even the FIRST clear
    assert rsi.is_halted(d)
    rsi.clear_halt(d, decision="accept the finding on record")
    assert not rsi.is_halted(d)
    ev = [json.loads(ln) for ln in (d / "run.ndjson").read_text().splitlines()]
    assert [e["decision"] for e in ev if e["event"] == "halt_cleared"] == ["accept the finding on record"]


def test_the_third_clear_of_a_review_halt_takes_only_a_checked_exit(tmp_path):
    """2026-11-16 (s04): 12 clears, 13 review runs, each clear a free-text line."""
    import llm_review_ledger as L
    d = _plan(tmp_path)
    st = json.loads((d / "run_state.json").read_text())
    st["halt_clears"] = {"s05": 2, "s06": 2}
    (d / "run_state.json").write_text(json.dumps(st))
    (tmp_path / "a.py").write_text("1")
    L.record(L.context(str(d), "s05.high.codex", str(tmp_path), ["a.py"]), [
        {"kind": "finding", "attempt": 1, "fid": "f1", "file": "a.py", "line": 1,
         "severity": "high", "summary": "crash window", "status": "open"}])
    rsi.set_halt(d, "review failed", "s05")
    with pytest.raises(rsi.HaltClearRefused, match="--exit accept"):
        rsi.clear_halt(d, cost_report="3h", decision="one more review")     # free text: refused
    with pytest.raises(rsi.HaltClearRefused, match="1 open blocking"):
        rsi.clear_halt(d, cost_report="3h", exit_="accept")                 # nothing accepted yet
    assert rsi.is_halted(d)
    (d / "_verify_state" / "s05.accepted.json").write_text(json.dumps({"accepted": [
        {"file": "a.py", "contains": "crash window", "reason": "proved by a test"}]}))
    rsi.clear_halt(d, cost_report="3h", exit_="accept")
    assert not rsi.is_halted(d)

    rsi.set_halt(d, "tests failed", "s06")           # control: not a review halt, no exit needed
    rsi.clear_halt(d, cost_report="1h")
    assert not rsi.is_halted(d)


@pytest.mark.parametrize("per_round,advice", [
    ((8, 2, 2, 1), "converging"),                 # 2026-12-03 s01: it fell
    ((2, 2), "split"), ((1, 3), "split"),
    ((3, 3, 6, 3, 1), "rose during the loop"),    # 2026-12-14 s09: fell only at the end
    ((3, 2, 2, 6, 2), "rose during the loop"),    # 2026-12-14 s07
])
def test_the_halt_advice_follows_the_whole_count_history(tmp_path, per_round, advice):
    import halt_clears
    vs = tmp_path / "_verify_state"
    vs.mkdir()
    rows, n = [], 0
    for attempt, k in enumerate(per_round, 1):
        for _ in range(k):
            n += 1
            rows.append({"kind": "finding", "attempt": attempt, "fid": f"f{n}"})
    (vs / "s01.medium.claude.findings.ndjson").write_text("\n".join(map(json.dumps, rows)))
    line = halt_clears.rounds_line(tmp_path, "s01")
    assert f"new findings per round {','.join(map(str, per_round))}" in line
    said = [a for a in ("converging", "split", "rose during the loop") if a in line]
    assert said == [advice], line


def test_an_empty_answer_file_is_a_bad_argument_not_a_bare_clear(tmp_path):
    d = _plan(tmp_path)
    rsi.set_halt(d, "gate failed", "s05")
    with pytest.raises(SystemExit):
        rsi.clear_halt(d, answer_file="")
    assert rsi.is_halted(d)                             # the empty path cleared nothing


def test_archived_redispatch_ledgers_do_not_block_clear_halt(tmp_path):
    """Archived `<sid>.r<N>.*.findings.ndjson` files from redispatch are history, not live findings."""
    import halt_clears
    import llm_review_ledger as L

    d = _plan(tmp_path)
    st = json.loads((d / "run_state.json").read_text())
    st["halt_clears"] = {"s05": 2}
    (d / "run_state.json").write_text(json.dumps(st))
    (tmp_path / "a.py").write_text("1")
    # Archived ledger has an unaccepted high finding from a superseded redispatch round
    L.record(L.context(str(d), "s05.r1.high.claude", str(tmp_path), ["a.py"]), [
        {"kind": "finding", "attempt": 1, "fid": "f-old", "file": "a.py", "line": 1,
         "severity": "high", "summary": "stale finding from r1", "status": "open"},
        {"kind": "finding", "attempt": 2, "fid": "f-old2", "file": "a.py", "line": 1,
         "severity": "high", "summary": "stale finding 2 from r1", "status": "open"}])
    # Live ledger has one accepted finding
    L.record(L.context(str(d), "s05.high.claude", str(tmp_path), ["a.py"]), [
        {"kind": "finding", "attempt": 1, "fid": "f-live", "file": "a.py", "line": 1,
         "severity": "high", "summary": "live finding", "status": "open"}])
    (d / "_verify_state" / "s05.accepted.json").write_text(json.dumps({"accepted": [
        {"file": "a.py", "contains": "live finding", "reason": "verified"}]}))

    assert [name for name, _ in halt_clears._ledgers(d, "s05")] == ["s05.high.claude"]
    assert halt_clears.open_unaccepted(d, "s05") == []
    assert halt_clears.rounds_line(d, "s05") == ""
    rsi.set_halt(d, "review failed", "s05")
    rsi.clear_halt(d, cost_report="1h", exit_="accept")
    assert not rsi.is_halted(d)
