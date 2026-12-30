"""Link a real owner question to its answer and the next matching action."""

import json

import auto_policy as ap
import gate_timing as gt
import pytest
import run_state_io as rsi
import ship_state_io as ssio


def _start(plan):
    ap.set_auto_mode(plan, True)
    rsi.log_event(plan, "dispatch_started", session_ids=["s01"])
    rsi.log_event(plan, "auto_decision", session_ids=["s01"], chosen_option=1)
    rsi.log_event(plan, "halt_set", session_ids=["s01"], reason="private text")


def test_link_one_question_to_the_actual_answer_and_action(tmp_path, monkeypatch):
    import owner_wait as ow

    _start(tmp_path)
    original = rsi.load_state(tmp_path)
    rsi.log_event(tmp_path, "checkpoint_reached", session_ids=["s02"])
    monkeypatch.setattr(rsi, "_now", lambda: "2026-12-21T11:00:00+00:00")
    ref = ow.request(tmp_path, ["s01", "s02"], "checkpoint", "1")
    assert ow.request(tmp_path, ["s01", "s02"], "checkpoint", "1") == ref
    with pytest.raises(ValueError):
        ow.reply(tmp_path, "wrong", "1")
    monkeypatch.setattr(rsi, "_now", lambda: "2026-12-21T11:04:30+00:00")
    ow.reply(tmp_path, ref, "2")
    with pytest.raises(ValueError):
        ow.reply(tmp_path, ref, "1")
    rsi.log_event(tmp_path, "halt_cleared", session="s01", answered=True)
    rsi.log_event(tmp_path, "dispatch_started", session_ids=["s03"])
    row = ow.report([tmp_path])["runs"][0]
    assert row["requests"] == 1 and row["replies"] == 1 and row["agreed"] == 0
    assert row["wait_minutes"] == 4.5 and row["resumed"] == []
    assert "private text" not in json.dumps(row)
    rsi.log_event(tmp_path, "dispatch_started", session_ids=["s02"])
    assert ow.report([tmp_path])["runs"][0]["resumed"] == [
        {"request_id": ref, "action": "dispatch_started", "sessions": ["s02"]}]
    assert rsi.load_state(tmp_path) == original


def test_next_twenty_exclude_old_logs_and_count_incomplete(tmp_path):
    import owner_wait as ow

    old = tmp_path / "legacy"
    old.mkdir()
    (old / "run.ndjson").write_text('{"event":"dispatch_started","auto_mode":true}\n')
    plans = []
    for i in range(21):
        p = tmp_path / f"p{i:02}"
        p.mkdir()
        plans.append(p)
        _start(p)
    p = plans[0]
    gt.log_run(p, "verify", "s01", "check", 3.5, ssio.argv_outcome({"returncode": 1}))
    gt.log_run(p, "verify", "s01", "check", 1, ssio.argv_outcome({"timed_out": True}))
    rsi.log_event(p, "gate_completed", attempt_ms=[3470], attempt_usd=[None])
    rsi.log_event(p, "auto_accept_open", session_ids=["s01"], findings=["a", "b"])
    rsi.log_event(p, "verify_passed", session_ids=["s01"], then="DONE")
    rsi.log_event(p, "dispatch_started", session_ids=["s01"])
    rsi.log_event(p, "plan_finish", action="finished", mode="apply")
    ow.request(plans[1], ["s01"], "scope", "2")
    report = ow.report([old, *plans, p])
    assert len(report["runs"]) == 20 and report["untracked"] == 1
    assert report["incomplete"] == 19 and report["at_cap"] == 1
    run = report["runs"][0]
    assert run["requests"] == 0 and run["gate_seconds"] == 4.5 and run["failed_checks"] == 1
    assert run["indeterminate_checks"] == 1
    assert run["accepted_findings"] == 2 and run["reopened"] == 1 and run["unknown_costs"] == 1
    assert report["runs"][1]["pending"] == 1
    assert report["runs"][1]["gate_seconds"] is None


def test_no_fabricated_answer_or_stop(tmp_path):
    import owner_wait as ow

    _start(tmp_path)
    with pytest.raises(ValueError):
        ow.request(tmp_path, ["unknown"], "scope", "1")
    ref = ow.request(tmp_path, ["s01"], "scope", "1")
    rsi.log_event(tmp_path, "dispatch_started", session_ids=["s01"])
    with pytest.raises(ValueError):
        ow.reply(tmp_path, ref, "1")
    assert ow.report([tmp_path])["runs"][0]["replies"] == 0


def test_missing_plan_is_not_created_and_an_answered_card_is_not_reasked(tmp_path):
    import owner_wait as ow

    missing = tmp_path / "typo"
    with pytest.raises(OSError):
        ow.request(missing, [], "checkpoint", "none")
    assert not missing.exists()
    _start(tmp_path)
    ref = ow.request(tmp_path, ["s01"], "scope", "2")
    ow.reply(tmp_path, ref, "2")
    with pytest.raises(ValueError):
        ow.request(tmp_path, ["s01"], "scope", "2")


def test_workspace_selects_one_copy_and_flags_diverging_histories(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    import owner_wait as ow

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _start(first)
    (second / "run.ndjson").write_bytes((first / "run.ndjson").read_bytes())
    ow.request(second, ["s01"], "checkpoint", "1")
    group = SimpleNamespace(copies=[SimpleNamespace(plan_dir=p) for p in (first, second)])
    monkeypatch.setattr(ow, "_workspace", lambda: ([group], []))
    ow.main(["report"])
    report = json.loads(capsys.readouterr().out)
    assert [r["plan"] for r in report["runs"]] == [str(second.resolve())]
    rsi.log_event(first, "dispatch_started", session_ids=["s02"])
    ow.main(["report"])
    report = json.loads(capsys.readouterr().out)
    assert not report["runs"] and report["errors"][0]["error"] == "divergent journals"
