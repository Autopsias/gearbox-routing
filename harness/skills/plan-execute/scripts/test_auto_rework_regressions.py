"""Regression tests for S06 round-4 fixes: non-zero failed review counts & sibling clock resume."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

import article_block as ab
import auto_policy as ap
import auto_policy_state as aps
import auto_rework as arw
import run as run_cli
import run_state_io as rsi
from test_auto_rework import _make_findings, _next_pass, _review_plan, _run_skill_fail, _write_tmp
from test_verify import _begin_doing, _verify_sess, make_plan, write_closeout
import verify as vfy
import verifier_park as vpk


def test_skill_review_medium_findings_and_never_zero_on_failed_gate(tmp_path: Path) -> None:
    """Skill review gate with 3 medium findings records [3, 3, 3] and halts before max_rework=4.

    Still a HALT under rn-02 (Rail 5 accept): the gate is a skill gate fed through verify_record
    with no llm_review_ledger history (missing history -> halt), and the stagnation trips at
    round 2, before the round-2 consolidation ever ran. The eligible case, with a real ledger
    on an LLM review gate, is test_auto_accept_open.py."""
    med_3 = "```json\n" + json.dumps([
        {"file": "a.py", "line": 10, "severity": "medium", "summary": "med issue 1"},
        {"file": "b.py", "line": 20, "severity": "medium", "summary": "med issue 2"},
        {"file": "c.py", "line": 30, "severity": "medium", "summary": "med issue 3"},
    ]) + "\n```"
    p_med = _review_plan(tmp_path / "med3", max_rework=1, rounds=4)
    ap.set_auto_mode(p_med, True)
    vfy.verify_begin(p_med, "s01")
    assert _run_skill_fail(p_med, tmp_path, "m1", med_3)["action"] == "rework"
    _next_pass(p_med)
    assert _run_skill_fail(p_med, tmp_path, "m2", med_3)["action"] == "rework"
    _next_pass(p_med)
    r3 = _run_skill_fail(p_med, tmp_path, "m3", med_3)
    assert r3["action"] == "halted" and "non-shrinking" in r3["reason"]
    st = json.loads((p_med / "_verify_state" / "s01.json").read_text())
    assert [e["count"] for e in st["findings_by_gate"]["gate:rev"]] == [3, 3, 3]

    # Failed llm-review gate with only medium findings or empty [] NEVER returns count == 0
    cnt_med, sig_med, _ = arw.extract_blocking_findings(med_3, gate="gate:llm-review-medium")
    assert cnt_med == 3 and sig_med
    cnt_empty, sig_empty, _ = arw.extract_blocking_findings("```json\n[]\n```", gate="gate:llm-review-medium")
    assert cnt_empty == 1 and sig_empty


def test_sibling_clock_reopens_on_plan_resume_and_verify_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Halt + plan-wide on_resume reopens in-flight sibling clocks; verify steps keep clock running."""
    p_sib = tmp_path / "sib"
    p_sib.mkdir()
    gdict = {"rev": {"kind": "skill", "skill": "code-review", "args": ""}}
    s1 = _verify_sess(["rev"], max_rework=1)
    s1["id"] = "s01"
    s2 = _verify_sess(["rev"], max_rework=1)
    s2["id"] = "s02"
    s3 = _verify_sess(["rev"], max_rework=1)
    s3["id"] = "s03"
    plan_dir = make_plan(p_sib, [s1, s2, s3], gates=gdict)
    ab.apply_mutation(plan_dir / "PLAN.html", "s03", status="AWAITS_REVIEW", note="parked")

    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01", "s02"])
    _begin_doing(plan_dir, "s01")
    _begin_doing(plan_dir, "s02")

    # +60s: s01 triggers plan halt -> pauses all clocks
    monkeypatch.setattr(time, "time", lambda: t0 + 60.0)
    rsi.set_halt(plan_dir, "s01 failed", "s01")
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is True

    # Plan-wide --resume (no session_id): reopens in-flight s02, does NOT reopen parked s03
    arw.on_resume(plan_dir)
    monkeypatch.setattr(time, "time", lambda: t0 + 60.0 + 72_100.0)
    el2 = ap.clock_elapsed(plan_dir, "s02")
    assert el2["paused"] is False and el2["session_active_elapsed_s"] > 36_000.0
    assert ap.clock_elapsed(plan_dir, "s03")["session_active_elapsed_s"] == 0.0
    halt = arw.check_wall_clock_expiry(plan_dir, "s02")
    assert halt is not None and halt["action"] == "halted" and "wall-clock cap reached" in halt["reason"]

    # Defense in depth: ensure_clock_running reopens a closed interval on verify_record when unpaused
    p_ens = _review_plan(tmp_path / "ens", max_rework=1)
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(p_ens, True)
    arw.on_begin(p_ens, ["s01"])
    ap.clock_pause(p_ens, "s01", now=t0 + 10.0)  # session closed, plan unpaused
    vfy.verify_begin(p_ens, "s01")
    monkeypatch.setattr(time, "time", lambda: t0 + 20.0)
    vfy.verify_record(p_ens, "s01", "gate:rev", "failed", str(_write_tmp(tmp_path, "ens_f.txt", _make_findings(1, "e"))))
    monkeypatch.setattr(time, "time", lambda: t0 + 120.0)
    assert ap.clock_elapsed(p_ens, "s01")["session_active_elapsed_s"] >= 110.0


def test_clear_halt_plain_plan_sibling_verify_reopens_clock_and_halts_on_wall_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """clear-halt + plain plan leaves clock paused; sibling verify_begin resumes it so 5.5h halts."""
    p_root = tmp_path / "ch_plain"
    p_root.mkdir()
    gdict = {"rev": {"kind": "skill", "skill": "code-review", "args": ""}}
    s1 = _verify_sess(["rev"], max_rework=1, id="s01", items=["it-1"])
    s2 = _verify_sess(["rev"], max_rework=1, id="s02", items=["it-2"])
    plan_dir = make_plan(p_root, [s1, s2], gates=gdict)
    write_closeout(plan_dir, "s02")

    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01", "s02"])
    _begin_doing(plan_dir, "s01")
    _begin_doing(plan_dir, "s02")

    # +60s: s01 halts the plan -> pauses clock; ensure_clock_running stays no-op while halted
    monkeypatch.setattr(time, "time", lambda: t0 + 60.0)
    rsi.set_halt(plan_dir, "s01 failed", "s01")
    arw.ensure_clock_running(plan_dir, "s02")
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is True

    # Operator runs clear-halt + plain plan (no --resume): halt.set=False AND clock immediately unpaused
    run_cli.cmd_clear_halt(plan_dir)
    run_cli.cmd_plan(plan_dir, resume=False, only_session=None)
    capsys.readouterr()
    assert rsi.is_halted(plan_dir) is False
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is False

    # Sibling s02 starts verify -> clock stays running
    monkeypatch.setattr(time, "time", lambda: t0 + 120.0)
    beg = vfy.verify_begin(plan_dir, "s02")
    assert beg["action"] == "invoke-skill"
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is False

    # Advance 5.5 hours -> verify_record still passes (all gates passed; cap only stops new rework)
    monkeypatch.setattr(time, "time", lambda: t0 + 120.0 + 5.5 * 3600.0)
    rec = vfy.verify_record(plan_dir, "s02", "gate:rev", "done")
    assert rec["action"] == "passed"


def test_clear_halt_plain_plan_no_verify_sibling_halts_on_wall_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Exact repro: on_begin([s01, s02]) -> +60s -> set_halt -> clear-halt -> plain plan -> +5h -> on_apply_before_done HALTS."""
    p_root = tmp_path / "ch_noverify"
    p_root.mkdir()
    s1 = _verify_sess([], id="s01", items=["it-1"])
    s2 = _verify_sess([], id="s02", items=["it-2"])
    s1.pop("verify", None)
    s2.pop("verify", None)
    plan_dir = make_plan(p_root, [s1, s2], gates={})

    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01", "s02"])
    _begin_doing(plan_dir, "s01")
    _begin_doing(plan_dir, "s02")

    # +60s: s01 halts the plan -> pauses all clocks
    monkeypatch.setattr(time, "time", lambda: t0 + 60.0)
    rsi.set_halt(plan_dir, "s01 failed", "s01")
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is True

    # clear-halt + plain plan (resume=False): cmd_clear_halt immediately unpauses clock & reopens s02
    run_cli.cmd_clear_halt(plan_dir)
    run_cli.cmd_plan(plan_dir, resume=False, only_session=None)
    capsys.readouterr()
    assert rsi.is_halted(plan_dir) is False
    assert ap.clock_elapsed(plan_dir, "s02")["paused"] is False

    # +21h: no-verify sibling s02 finishes -> on_apply_before_done HALTS on active wall-clock expiry
    monkeypatch.setattr(time, "time", lambda: t0 + 60.0 + 21.0 * 3600.0)
    halt = arw.on_apply_before_done(plan_dir, "s02", "DONE", verify_pending=False)
    assert halt is not None and halt["action"] == "halted" and "wall-clock cap reached" in halt["reason"]


def test_indeterminate_on_box_park_pauses_clock_so_verified_on_box_after_1h_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """vpk.indeterminate parking AWAITS_REVIEW pauses session clock so verified-on-box after 1h does NOT halt."""
    p_root = tmp_path / "ind_park"
    p_root.mkdir()
    gdict = {
        "onbox": {
            "kind": "argv",
            "argv": ["python3", "-c", f"print({vpk.MARKER!r}); import sys; sys.exit(2)"],
            "indeterminate_exit": 2,
        },
    }
    s1 = _verify_sess(["onbox"], max_rework=1, id="s01", items=["it-1"])
    plan_dir = make_plan(p_root, [s1], gates=gdict)
    write_closeout(plan_dir, "s01")

    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01"])
    _begin_doing(plan_dir, "s01")
    beg = vfy.verify_begin(plan_dir, "s01")
    assert beg["action"] == "run-argv"

    # +30s: argv gate returns indeterminate with on_box_human marker -> parks AWAITS_REVIEW & pauses s01 clock
    monkeypatch.setattr(time, "time", lambda: t0 + 30.0)
    res = vfy.verify_run_argv(plan_dir, "s01", "gate:onbox")
    assert res["action"] == "awaits-review"
    ivs = aps._load_clock(plan_dir)["sessions"]["s01"]["intervals"]
    assert ivs and ivs[-1][1] is not None

    # +1h human wait (3600s > 45m session cap): verified-on-box MUST NOT halt on wall-clock
    monkeypatch.setattr(time, "time", lambda: t0 + 30.0 + 3600.0)
    resolved = vpk.resolve(plan_dir, "s01", "verified-on-box", note="human checked")
    assert resolved["action"] == "done" and resolved["verifier_disposition"] == vpk.VERIFIED_ON_BOX
    assert ap.clock_elapsed(plan_dir, "s01")["session_active_elapsed_s"] < 60.0


def test_verify_early_returns_do_not_open_unclosed_clock_intervals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_begin on already-verified and verify_record/finalize on missing state open no interval."""
    p_fin = _review_plan(tmp_path / "fin", max_rework=1)
    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(p_fin, True)
    arw.on_begin(p_fin, ["s01"])
    vfy.verify_begin(p_fin, "s01")
    monkeypatch.setattr(time, "time", lambda: t0 + 10.0)
    assert vfy.verify_record(p_fin, "s01", "gate:rev", "done")["action"] == "passed"
    assert vfy.verify_finalize(p_fin, "s01")["action"] == "done"

    # After finalize, s01's clock interval is closed
    before = aps._load_clock(p_fin)["sessions"]["s01"]["intervals"]
    assert before and before[-1][1] is not None

    # Re-calling verify_begin or verify_record on already-passed session MUST NOT open a new interval
    monkeypatch.setattr(time, "time", lambda: t0 + 30.0)
    assert vfy.verify_begin(p_fin, "s01")["action"] == "already-verified"
    assert vfy.verify_begin(p_fin, "s01", resume=True)["action"] == "already-verified"
    assert vfy.verify_record(p_fin, "s01", "gate:rev", "done")["action"] == "passed"
    after = aps._load_clock(p_fin)["sessions"]["s01"]["intervals"]
    assert after == before and after[-1][1] is not None

    # verify_record / verify_finalize on a session with no verify state MUST NOT open an interval
    assert vfy.verify_record(p_fin, "s99", "gate:rev", "done")["action"] == "error"
    assert vfy.verify_finalize(p_fin, "s99")["action"] == "error"
    assert "s99" not in aps._load_clock(p_fin)["sessions"]
