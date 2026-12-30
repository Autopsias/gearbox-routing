#!/usr/bin/env python3
"""End-to-end wiring tests for S03: stuck_council host dispatch in plan-execute rework."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_accept_open as aao  # noqa: E402
import auto_policy as ap  # noqa: E402
import auto_rework as arw  # noqa: E402
import rework  # noqa: E402
import run_state_io as rsi  # noqa: E402
import stuck_council as sc  # noqa: E402
import stuck_protocol as sp  # noqa: E402
from test_shipping import make_plan  # noqa: E402

_DIAG_ANSWER = (
    "Falsifiable diagnosis: the validator checks the raw field before normalization. "
    "Discriminating test: pass a mixed-case value to validate_item and assert it succeeds."
)
_REVIEW_FINDING = (
    '```json\n[{"file": "scripts/parser.py", "line": 42, "severity": "high", '
    '"summary": "unbounded loop on malformed header"}]\n```'
)
_TECH_ERR = "Traceback:\n  File '/app/worker.py', line 19\nValueError: shard offset mismatch"


def _make_plan_in_repo(tmp_path: Path, repo_name: str = "clean-repo") -> tuple[Path, Path]:
    repo = tmp_path / repo_name
    plans = repo / "_plans"
    plans.mkdir(parents=True)
    sessions = [{"id": "s01", "title": "S1", "model": "Sonnet", "items": ["w-01"], "prompt": "implement parser"}]
    plan_dir = Path(make_plan(plans, sessions))
    arw.sync_auto_overrides(plan_dir, {"auto_max_rework": 4})  # these tests need a third round
    return repo, plan_dir


def _events(plan_dir: Path, name: str) -> list[dict[str, Any]]:
    p = plan_dir / "run.ndjson"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and json.loads(ln).get("event") == name]


def _make_fake_dispatcher(calls: list[dict[str, Any]], *, status: str = "ok", answer: str = _DIAG_ANSWER, raise_exc: Exception | None = None):
    def _dispatch(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if raise_exc is not None:
            raise raise_exc
        guest = (kwargs.get("guests") or ["codex"])[0]
        return {
            "mode": "one_shot", "status": status, "caller": kwargs.get("caller"),
            "providers_called": 1 if status == "ok" else 0, "egress_cleared": True,
            "results": {guest: {"status": status, "answer": answer, "guest": guest}},
        }
    return _dispatch


def _install_dispatcher(monkeypatch: pytest.MonkeyPatch, fake: Any) -> None:
    orig = sc.run_host_diagnosis

    def _wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("dispatcher", fake)
        return orig(*args, **kwargs)

    monkeypatch.setattr(sc, "run_host_diagnosis", _wrapped)


def test_stagnation_dispatches_once_before_terminal_transition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """First post-consolidation stagnation dispatches once, reserves episode, writes fenced diagnosis,
    logs council_diagnosis_completed with egress_cleared=True, and consumes one bounded rework;
    repeated same-episode stagnation makes 0 calls and halts cleanly."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    ap.set_auto_mode(plan_dir, True)
    calls: list[dict[str, Any]] = []
    _install_dispatcher(monkeypatch, _make_fake_dispatcher(calls))

    # Seed attempt 1 of review-findings so attempt 2 reaches consecutive == 2
    sp.record_failure(plan_dir, "s01", _REVIEW_FINDING)
    state: dict[str, Any] = {
        "session_id": "s01", "gates": ["llm-review-medium"], "gate_status": {"llm-review-medium": "pending"},
        "on_fail": "rework", "max_rework": 4, "rework_count": 3, "failures": {},
        "consolidation_done": True,
        "findings_by_gate": {"llm-review-medium": [{"attempt": 1, "count": 2}, {"attempt": 2, "count": 2}, {"attempt": 3, "count": 2}]},
    }
    res1 = rework._gate_failed(plan_dir, "s01", state, "llm-review-medium", _REVIEW_FINDING)
    assert res1["action"] == "rework", res1
    assert len(calls) == 1
    assert calls[0]["caller"] == "plan-execute"
    assert calls[0]["trigger_kind"] == "stuck_diagnosis"
    assert calls[0]["trigger_artifact"]["stagnation_or_dissent"] is True

    fb_text = Path(res1["feedback_file"]).read_text(encoding="utf-8")
    assert "## Council diagnosis (falsifiable hypothesis — verify locally, never waive)" in fb_text
    assert "===BEGIN UNTRUSTED COUNCIL DIAGNOSIS" in fb_text
    assert "Discriminating test:" in fb_text

    completed = _events(plan_dir, "council_diagnosis_completed")
    assert len(completed) == 1
    assert completed[0]["egress_cleared"] is True
    assert completed[0]["providers_called"] == 1
    assert completed[0]["stagnation_or_dissent"] is True

    run_state = rsi.load_state(plan_dir)
    assert run_state["council_diagnosis"]["s01"]["calls"] == 1

    # Second stagnation on the SAME episode (even if max_rework still had room): 0 additional calls, halts cleanly
    state["rework_count"] = 3
    res2 = rework._gate_failed(plan_dir, "s01", state, "llm-review-medium", _REVIEW_FINDING)
    assert res2["action"] == "halted", res2
    assert len(calls) == 1
    skipped = _events(plan_dir, "council_diagnosis_skipped")
    assert any(ev.get("reason") == "episode_cap_reached" for ev in skipped)


def test_technical_failure_trigger_a_dispatches_once_before_rework(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Trigger A dispatches once on technical failure #2 before rework re-dispatch, then caps at 0 on #3."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    calls: list[dict[str, Any]] = []
    _install_dispatcher(monkeypatch, _make_fake_dispatcher(calls))

    state: dict[str, Any] = {
        "session_id": "s01", "gates": ["unit-tests"], "gate_status": {"unit-tests": "pending"},
        "on_fail": "rework", "max_rework": 5, "rework_count": 0, "failures": {},
    }
    r1 = rework._gate_failed(plan_dir, "s01", state, "unit-tests", _TECH_ERR)
    assert r1["action"] == "rework" and len(calls) == 0

    r2 = rework._gate_failed(plan_dir, "s01", state, "unit-tests", _TECH_ERR)
    assert r2["action"] == "rework" and len(calls) == 1
    assert "## Council diagnosis (falsifiable hypothesis — verify locally, never waive)" in Path(r2["feedback_file"]).read_text(encoding="utf-8")

    r3 = rework._gate_failed(plan_dir, "s01", state, "unit-tests", _TECH_ERR)
    assert r3["action"] == "rework" and len(calls) == 1


def test_provider_error_keeps_episode_consumed_and_falls_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider errors log council_diagnosis_failed, keep episode consumed (no retry), and preserve halt."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    ap.set_auto_mode(plan_dir, True)
    calls: list[dict[str, Any]] = []
    _install_dispatcher(monkeypatch, _make_fake_dispatcher(calls, raise_exc=TimeoutError("guest timed out")))

    sp.record_failure(plan_dir, "s01", _REVIEW_FINDING)
    state: dict[str, Any] = {
        "session_id": "s01", "gates": ["llm-review-medium"], "gate_status": {"llm-review-medium": "pending"},
        "on_fail": "rework", "max_rework": 4, "rework_count": 3, "failures": {},
        "consolidation_done": True,
        "findings_by_gate": {"llm-review-medium": [{"attempt": 1, "count": 2}, {"attempt": 2, "count": 2}, {"attempt": 3, "count": 2}]},
    }
    res = rework._gate_failed(plan_dir, "s01", state, "llm-review-medium", _REVIEW_FINDING)
    assert res["action"] == "halted"
    assert len(calls) == 1
    assert len(_events(plan_dir, "council_diagnosis_failed")) == 1
    assert rsi.load_state(plan_dir)["council_diagnosis"]["s01"]["calls"] == 1

    # Clearing halt and retrying same episode still makes 0 calls
    rsi.clear_halt(plan_dir, decision="retry after timeout check")
    res2 = sc.run_host_diagnosis(plan_dir, "s01", sp.last_failure(plan_dir, "s01"), _REVIEW_FINDING, Path(res["feedback_file"]), stagnation_or_dissent=True, dispatcher=_make_fake_dispatcher(calls))
    assert res2["status"] == "skipped" and len(calls) == 1


def test_excluded_failures_make_zero_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Permission, auth, policy, indeterminate, and BLOCKED-closeout failures make 0 Council calls."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    calls: list[dict[str, Any]] = []
    fake = _make_fake_dispatcher(calls)
    fb = plan_dir / "_verify_state" / "s01.feedback.md"
    fb.parent.mkdir(parents=True, exist_ok=True)
    fb.write_text("# feedback\n", encoding="utf-8")

    for sid, excerpt, co_res in (
        ("s_perm", "PermissionError: permission denied opening lock file", None),
        ("s_auth", "AuthenticationError: 401 unauthorized login required", None),
        ("s_pol", "CallerPolicyError: policy refusal on locked check", None),
        ("s_ind", "[llm-review-gate] level=medium verdict=indeterminate\nreviewer timed out", None),
        ("s_blk", _TECH_ERR, "BLOCKED"),
    ):
        sp.record_failure(plan_dir, sid, excerpt, closeout_result=co_res)
        rec = sp.record_failure(plan_dir, sid, excerpt, closeout_result=co_res)
        out = sc.run_host_diagnosis(plan_dir, sid, rec, excerpt, fb, dispatcher=fake)
        assert out["status"] == "skipped", (sid, out)
    assert calls == []


def test_rails_1_to_4_accept_open_and_consolidate_make_zero_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rails 1-4 halt, accept_open, and round-2 consolidate all run with 0 Council calls."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    ap.set_auto_mode(plan_dir, True)
    calls: list[dict[str, Any]] = []
    _install_dispatcher(monkeypatch, _make_fake_dispatcher(calls))

    # 1. Rail 2 / Rail 3 safety halt -> 0 calls
    gitleaks_out = "gitleaks failed: secret detected in fixture output"
    sp.record_failure(plan_dir, "s01", gitleaks_out)
    st_rail: dict[str, Any] = {
        "session_id": "s01", "gates": ["gitleaks"], "gate_status": {"gitleaks": "pending"},
        "on_fail": "rework", "max_rework": 4, "rework_count": 1, "failures": {},
    }
    r_rail = rework._gate_failed(plan_dir, "s01", st_rail, "gitleaks", gitleaks_out)
    assert r_rail["action"] == "halted" and "safety rail" in r_rail["reason"]
    assert calls == []
    rsi.clear_halt(plan_dir, decision="reset for next case")
    sp.clear(plan_dir, "s01")

    # 2. Round-2 consolidate -> 0 calls
    sp.record_failure(plan_dir, "s01", _REVIEW_FINDING)
    st_cons: dict[str, Any] = {
        "session_id": "s01", "gates": ["llm-review-medium"], "gate_status": {"llm-review-medium": "pending"},
        "on_fail": "rework", "max_rework": 4, "rework_count": 2, "failures": {},
        "consolidation_done": False,
        "findings_by_gate": {"llm-review-medium": [{"attempt": 1, "count": 3}, {"attempt": 2, "count": 2}]},
    }
    r_cons = rework._gate_failed(plan_dir, "s01", st_cons, "llm-review-medium", _REVIEW_FINDING)
    assert r_cons["action"] == "rework" and r_cons.get("consolidation") is True
    assert calls == []

    # 3. accept_open resolves stalled review gate -> 0 calls
    monkeypatch.setattr(aao, "try_accept_open", lambda *_a, **_kw: ({"gates": ["llm-review-medium"], "followup": "fu-1"}, ""))
    st_acc: dict[str, Any] = {
        "session_id": "s01", "gates": ["llm-review-medium"], "gate_status": {"llm-review-medium": "failed"},
        "on_fail": "rework", "max_rework": 4, "rework_count": 3, "failures": {},
        "consolidation_done": True,
        "findings_by_gate": {"llm-review-medium": [{"attempt": 1, "count": 2}, {"attempt": 2, "count": 2}, {"attempt": 3, "count": 2}]},
    }
    fb = plan_dir / "_verify_state" / "s01.feedback.md"
    acc_res = arw.evaluate_auto_failure(plan_dir, "s01", st_acc, "llm-review-medium", _REVIEW_FINDING, fb, stuck=sp.last_failure(plan_dir, "s01"))
    assert acc_res is not None and acc_res[0] == "accept_open"
    assert calls == []


def test_restricted_repo_skips_pre_reservation_and_logs_auto_events(tmp_path: Path) -> None:
    """Restricted repo (.env marker) skips before reserving episode and records auto_events.ndjson."""
    repo, plan_dir = _make_plan_in_repo(tmp_path, repo_name="restricted-repo")
    (repo / ".env").write_text("APP_ENV=local\n", encoding="utf-8")
    state_root = tmp_path / "council-state"
    fb = plan_dir / "_verify_state" / "s01.feedback.md"
    fb.parent.mkdir(parents=True, exist_ok=True)
    fb.write_text("# feedback\n", encoding="utf-8")
    calls: list[dict[str, Any]] = []

    sp.record_failure(plan_dir, "s01", _TECH_ERR)
    rec = sp.record_failure(plan_dir, "s01", _TECH_ERR)
    res = sc.run_host_diagnosis(plan_dir, "s01", rec, _TECH_ERR, fb, repo_root=repo, dispatcher=_make_fake_dispatcher(calls), state_root=state_root)
    assert res["status"] == "skipped" and res["reason"] == "egress_refused"
    assert calls == []
    assert "council_diagnosis" not in rsi.load_state(plan_dir)
    assert len(_events(plan_dir, "council_diagnosis_skipped")) == 1

    auto_ev_path = state_root / "auto_events.ndjson"
    assert auto_ev_path.exists()
    rows = [json.loads(ln) for ln in auto_ev_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]["status"] == "skipped" and rows[0]["skip_reason"] == "egress_refused" and rows[0]["egress_cleared"] is False


def test_env_opt_out_disables_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PLAN_EXECUTE_COUNCIL_AUTO=0 skips diagnosis cleanly with 0 provider calls and no reservation."""
    repo, plan_dir = _make_plan_in_repo(tmp_path)
    monkeypatch.setenv("PLAN_EXECUTE_COUNCIL_AUTO", "0")
    fb = plan_dir / "_verify_state" / "s01.feedback.md"
    fb.parent.mkdir(parents=True, exist_ok=True)
    fb.write_text("# feedback\n", encoding="utf-8")
    calls: list[dict[str, Any]] = []

    sp.record_failure(plan_dir, "s01", _TECH_ERR)
    rec = sp.record_failure(plan_dir, "s01", _TECH_ERR)
    res = sc.run_host_diagnosis(plan_dir, "s01", rec, _TECH_ERR, fb, repo_root=repo, dispatcher=_make_fake_dispatcher(calls))
    assert res["status"] == "skipped" and res["reason"] == "disabled_by_env"
    assert calls == []
    assert "council_diagnosis" not in rsi.load_state(plan_dir)
    assert len(_events(plan_dir, "council_diagnosis_skipped")) == 1


def test_council_diagnosis_brief_technical_and_stagnation() -> None:
    """Brief builder covers both technical and review-stagnation episodes and forbids waiver votes."""
    tech = sp.council_diagnosis_brief({"class": "ValueError", "sig": "abc123", "technical_consecutive": 2, "locus": "valueerror: bad index"}, session_id="s03")
    assert "technical failure" in tech.lower() and "falsifiable" in tech.lower() and "discriminating test" in tech.lower()
    assert "do not vote to waive" in tech.lower()

    rev = sp.council_diagnosis_brief({"class": "review-findings", "sig": "def456", "consecutive": 2, "locus": "a.py|<n>|high|missing guard"}, session_id="s03", stagnation_or_dissent=True)
    assert "review-findings stagnation" in rev.lower() and "falsifiable" in rev.lower() and "discriminating test" in rev.lower()
    assert "do not vote to waive" in rev.lower()


def _technical_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *attempts: tuple[str, str | None, str], auto: bool = False):
    """Record each (gate, raw text, excerpt) as failed in one pass, then rework the last one."""
    _repo, plan_dir = _make_plan_in_repo(tmp_path)
    ap.set_auto_mode(plan_dir, auto)
    calls: list[dict[str, Any]] = []
    _install_dispatcher(monkeypatch, _make_fake_dispatcher(calls))
    sp.record_failure(plan_dir, "s01", _TECH_ERR)
    names = [a[0] for a in attempts]
    state: dict[str, Any] = {
        "session_id": "s01", "gates": names, "gate_status": dict.fromkeys(names, "pending"),
        "on_fail": "rework", "max_rework": 3, "rework_count": 1, "failures": {},
    }
    for gate, raw, excerpt in attempts:
        arw.record_gate_attempt(plan_dir, "s01", state, gate, raw, excerpt, 1, passed=False)
    res = rework._gate_failed(plan_dir, "s01", state, names[-1], attempts[-1][2], telemetry_recorded=True)
    return res["action"], len(calls)


_SECRET_LINE = "secret detected\n"


@pytest.mark.parametrize("attempts", [
    [("unit-tests", _SECRET_LINE + _TECH_ERR, _TECH_ERR)],                          # cut out of the excerpt
    [("unit-tests", "", _SECRET_LINE + _TECH_ERR)],                                 # a note, no raw text
    [("held", _SECRET_LINE, "cut"), ("unit-tests", _TECH_ERR, _TECH_ERR)],          # an earlier gate of the pass
], ids=["cut", "note-only", "held-gate"])
def test_an_unsafe_failure_never_reaches_another_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attempts: Any) -> None:
    assert _technical_failure(tmp_path / "plain", monkeypatch, *attempts) == ("rework", 0)
    assert _technical_failure(tmp_path / "auto", monkeypatch, *attempts, auto=True) == ("halted", 0)


def test_a_safe_failure_still_gets_its_one_diagnosis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _technical_failure(tmp_path, monkeypatch, ("unit-tests", _TECH_ERR, _TECH_ERR)) == ("rework", 1)


def test_a_copy_without_the_council_skill_goes_on_with_the_rework(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def absent() -> Any:
        raise ModuleNotFoundError("No module named 'policy_auto'")

    monkeypatch.setattr(sc, "_load_policy_auto", absent)
    assert _technical_failure(tmp_path, monkeypatch, ("unit-tests", _TECH_ERR, _TECH_ERR)) == ("rework", 0)
    plan_dir = next((tmp_path / "clean-repo" / "_plans").rglob("run.ndjson")).parent
    assert [e["reason"] for e in _events(plan_dir, "council_diagnosis_skipped")] == ["council_absent"]
