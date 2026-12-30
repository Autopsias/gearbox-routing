"""Rail 5 default action under --auto: accept a stagnated review gate's small open findings.

Invariant matrix (rn-02): only MEDIUM and LOW open findings on an LLM review gate, after the
round-2 consolidation, are accepted; every other case halts exactly as before.
"""

from __future__ import annotations

from argparse import Namespace
import json
import os
from pathlib import Path
import subprocess

import pytest

import article_block as ab
import auto_policy as ap
from test_verify import _begin_doing, _verify_sess, make_plan, write_closeout
import verify as vfy

RULE = "1. The parser drops a row or miscounts a column. 2. A secret or credential reaches the logs."
REVIEW = {"llm-review-medium": {"kind": "argv", "argv": [
    "sh", "-c", "printf '```json\\n[]\\n```'; exit 1", "llm_review_gate.py", "--level", "medium"]}}
ARGS = Namespace(auto=True, auto_max_rework=5)


@pytest.fixture(autouse=True)
def _ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLLOWUP_LEDGER", str(tmp_path / "followups.json"))


def _plan(root: Path, gates: dict, *, rule: str | None = "default") -> Path:
    rule = RULE if rule == "default" else rule   # the guard allows only literal defaults
    root.mkdir(parents=True, exist_ok=True)
    sess = _verify_sess(list(gates), max_rework=1)
    if rule:
        sess["verify"]["blocking_rule"] = rule
    plan_dir = make_plan(root, [sess], gates=gates)
    subprocess.run(["git", "init", "-q", str(root / "proj")], check=True)  # restricted-path check needs a checkout
    write_closeout(plan_dir, "s01")
    _begin_doing(plan_dir, "s01")
    ap.set_auto_mode(plan_dir, True)
    return plan_dir


def _f(fid: str, sev: str, *, file: str = "src/parser.py", summary: str = "", rule: object = 1, status: str = "open") -> dict:
    return {"kind": "finding", "fid": fid, "file": file, "line": 7, "severity": sev,
            "summary": summary or f"row count off by one ({fid})", "status": status, "rule": rule}


def _write_attempt(plan_dir: Path, attempt: int, findings: list[dict]) -> None:
    led = plan_dir / "_verify_state" / "s01.medium.claude.findings.ndjson"
    led.parent.mkdir(parents=True, exist_ok=True)
    with open(led, "a", encoding="utf-8") as fh:
        for f in findings:
            fh.write(json.dumps({**f, "attempt": attempt}) + "\n")
        fh.write(json.dumps({"kind": "surface", "attempt": attempt, "hashes": {"src/parser.py": f"h{attempt}"},
                             "rule": RULE}) + "\n")   # the real gate stamps the rule it reviewed under


def _drive(plan_dir: Path, last: list[dict], *, first: list[dict] | None = None, sev: str = "medium",
           before_last=None) -> dict:
    """Shrink 3 -> 2 -> 1 (round-2 consolidation), then stall at one finding until the breaker trips.

    `last` is the open finding set of the two stalled rounds (attempts 4 and 5);
    `first` replaces attempt 1's set (for the legacy-history case)."""
    rounds = [first or [_f("aaa", sev), _f("bbb", "medium"), _f("ccc", "medium")],
              [_f("aaa", sev), _f("bbb", "medium"), _f("ccc", "medium", status="fixed")],
              [_f("aaa", sev), _f("bbb", "medium", status="fixed")],
              last, last]
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    res: dict = {}
    for i, recs in enumerate(rounds, 1):
        if i > 1:
            write_closeout(plan_dir, "s01")
            vfy.verify_begin(plan_dir, "s01", args=ARGS)
        _write_attempt(plan_dir, i, recs)
        if i == len(rounds) and before_last:
            before_last()
        res = vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium", args=ARGS)
        if i == 3:
            assert res.get("consolidation") is True, res
        if res["action"] != "rework":
            return res
    return res


def _decisions(plan_dir: Path, kind: str) -> list[str]:
    return [p.read_text() for p in sorted((plan_dir / "_decisions").glob("s01.auto-*.md"))
            if f'kind: "{kind}"' in p.read_text()]


def _events(plan_dir: Path, name: str) -> list[dict]:
    rows = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines() if ln.strip()]
    return [r for r in rows if r.get("event") == name]


def _followups(tmp_path: Path) -> list[dict]:
    p = tmp_path / "followups.json"
    return json.loads(p.read_text()) if p.exists() else []


def _status(plan_dir: Path) -> str | None:
    return ab.read_all_statuses((plan_dir / "PLAN.html").read_text()).get("s01")


# --------------------------------------------------------------------------- eligible rows
@pytest.mark.parametrize("sev", ["medium", "low"])
def test_stagnated_review_gate_with_small_findings_is_accepted(tmp_path: Path, sev: str) -> None:
    plan_dir = _plan(tmp_path / sev, REVIEW)
    res = _drive(plan_dir, [_f("aaa", sev)], sev=sev)
    print(f"[{sev.upper()} finding on stagnated review gate] action={res['action']}")
    assert res["action"] == "passed", res
    assert res["accepted_open"]["gates"] == ["gate:llm-review-medium"]
    rec = _decisions(plan_dir, "breaker_accept_open")
    assert len(rec) == 1 and "aaa" in rec[0] and f"[{sev}]" in rec[0] and "rule condition 1" in rec[0]
    print(f"  breaker_accept_open record: {len(rec)} ({rec[0].splitlines()[3]})")
    fu = _followups(tmp_path)
    assert len(fu) == 1 and fu[0]["key"].startswith("fixture-") and fu[0]["key"].endswith(":accepted-open") and fu[0]["title"] == "fixture: findings accepted under --auto"
    print(f"  keyed follow-ups: {[i['key'] for i in fu]}")
    led = (plan_dir / "_verify_state" / "s01.medium.claude.findings.ndjson").read_text().splitlines()
    last = json.loads([ln for ln in led if '"aaa"' in ln][-1])
    assert last["status"] == "noted" and last["policy"] == "followup"
    fin = vfy.verify_finalize(plan_dir, "s01", args=ARGS)
    assert fin["action"] == "done" and fin["final_status"] == "DONE" and _status(plan_dir) == "DONE"
    notes = json.loads((plan_dir / "_closeouts" / "s01.json").read_text())["notes"]
    assert "aaa" in notes["auto_accepted_open"]
    print(f"  finalize -> {fin['final_status']}; closeout notes list: {notes['auto_accepted_open'].splitlines()[1]}")


def test_one_keyed_follow_up_per_plan_across_two_accepts(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "twice", REVIEW)
    assert _drive(plan_dir, [_f("aaa", "medium")])["action"] == "passed"
    import auto_accept_open as aao
    again = aao.book_accept_followup(plan_dir, ["aaa [medium] src/parser.py:7 row count off by one"])
    fu = _followups(tmp_path)
    assert len(fu) == 1 and again == fu[0]["id"]


def test_a_later_accept_after_the_follow_up_closed_books_a_new_open_one(tmp_path: Path) -> None:
    import auto_accept_open as aao
    plan_dir = _plan(tmp_path / "closed", REVIEW)
    first = aao.book_accept_followup(plan_dir, ["aaa [medium] one"])
    assert first
    subprocess.run(["python3", str(aao._FOLLOWUP), "close", first, "--result", "done"], check=True, capture_output=True)
    second = aao.book_accept_followup(plan_dir, ["bbb [low] two"])
    fu = {i["id"]: i for i in _followups(tmp_path)}
    assert second != first and fu[second]["status"] == "open" and fu[first]["status"] == "done"


def test_accept_halts_when_the_closeout_notes_cannot_be_written(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "nocloseout", REVIEW)
    res = _drive(plan_dir, [_f("aaa", "medium")],
                 before_last=lambda: (plan_dir / "_closeouts" / "s01.json").write_text("not json"))
    assert res["action"] == "halted" and "closeout" in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)


# --------------------------------------------------------------------------- halting rows
HALT_ROWS = {   # case -> (open findings of the stalled rounds, the reason the accept was refused)
    "env_path": ([_f("aaa", "medium", file=".env", summary="loads the wrong value")], "restricted or unreadable path"),
    "critical": ([_f("aaa", "critical")], "severity 'critical'"),
    "high": ([_f("aaa", "high")], "severity 'high'"),
    "blocker": ([_f("aaa", "blocker")], "severity 'blocker'"),
    "security_keyword": ([_f("aaa", "medium", summary="security check skipped on the import path")], "security/secret/egress/auth"),
    "unparseable_severity": ([_f("aaa", "serious")], "severity 'serious'"),
    "rail_rule_condition": ([_f("aaa", "medium", rule=2)], "condition 2, which names a Rails 1-4 subject"),
    "unknown_rule_condition": ([_f("aaa", "medium", rule=7)], "condition 7, which the blocking rule does not state"),
    "unverifiable_beside_eligible": ([_f("aaa", "medium"), _f("ddd", "low", status="unverifiable")], "ddd is unverifiable"),
}


def _why(res: dict) -> str:
    return res.get("reason", "").split("not auto-accepted: ", 1)[-1][:150]


@pytest.mark.parametrize("case", sorted(HALT_ROWS))
def test_ineligible_open_findings_halt(tmp_path: Path, case: str) -> None:
    plan_dir = _plan(tmp_path / case, REVIEW)
    recs, why = HALT_ROWS[case]
    res = _drive(plan_dir, recs)
    print(f"[{case}] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and why in res["reason"], res
    assert "Do not ask when the pick is obvious" in res["reason"]
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)
    halt = _events(plan_dir, "auto_halt")[-1]
    assert halt["rail"] == ap.RAIL_CIRCUIT_BREAKER and halt["kind"] == "stagnation_halt" and halt["session"] == "s01"


@pytest.mark.parametrize("cap", ["plan_ceiling", "action_budget"])
def test_plan_ceiling_and_action_budget_still_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: str) -> None:
    import auto_rework as arw
    plan_dir = _plan(tmp_path / cap, REVIEW)

    def trip() -> None:
        if cap == "plan_ceiling":
            real = arw.ap.clock_elapsed
            monkeypatch.setattr(arw.ap, "clock_elapsed", lambda *a, **k: {**real(*a, **k), "plan_active_elapsed_s": 20 * 3600.0})
        else:
            monkeypatch.setattr(arw.ap, "get_auto_action_counts", lambda *a, **k: {"session_auto_actions": 8, "plan_auto_actions": 8})

    res = _drive(plan_dir, [_f("aaa", "medium")], before_last=trip)
    print(f"[{cap}] action={res['action']} reason={res.get('reason', '')[:110]}")
    assert res["action"] == "halted" and "not auto-accepted" not in res["reason"]
    assert not _decisions(plan_dir, "breaker_accept_open") and _events(plan_dir, "auto_halt")[-1]["kind"] == cap


def test_resume_rejects_downgrade_from_legacy_attempt_history(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "legacy", REVIEW)
    first = [_f("aaa", "high"), _f("bbb", "medium"), _f("ccc", "medium")]
    res = _drive(plan_dir, [_f("aaa", "medium")], first=first)
    print(f"[legacy-history HIGH->MEDIUM downgrade] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and "aaa severity 'high' in its ledger history" in res["reason"]
    assert not _decisions(plan_dir, "breaker_accept_open")


def test_zero_parsed_findings_halt(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "zero", REVIEW)
    res = _drive(plan_dir, [_f("aaa", "medium", status="fixed"), _f("eee", "medium", status="noted")])
    print(f"[zero open findings] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and "zero open findings" in res["reason"]


def test_failing_non_review_gate_halts_at_cap(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "pytest", {"tests": {"kind": "argv", "argv": ["sh", "-c", "echo 'FAILED t.py::x'; exit 1"]}}, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    res: dict = {}
    for i in range(6):
        if i:
            write_closeout(plan_dir, "s01")
            vfy.verify_begin(plan_dir, "s01", args=ARGS)
        res = vfy.verify_run_argv(plan_dir, "s01", "gate:tests", args=ARGS)
        if res["action"] != "rework":
            break
    print(f"[failing pytest gate, no review findings] action={res['action']} reason={res.get('reason', '')[:120]}")
    assert res["action"] == "halted" and "max_rework cap reached" in res["reason"]
    assert "not auto-accepted" not in res["reason"]   # halts at once, reason worded as before
    assert not _decisions(plan_dir, "breaker_accept_open") and _events(plan_dir, "auto_halt")[-1]["kind"] == "rework_exhausted"


def test_accepted_review_still_runs_pending_pytest(tmp_path: Path) -> None:
    gates = {**REVIEW, "tests": {"kind": "argv", "argv": ["sh", "-c", "echo 'FAILED t.py::x'; exit 1"]}}
    plan_dir = _plan(tmp_path / "pending", gates)
    res = _drive(plan_dir, [_f("aaa", "medium")])
    assert res["action"] == "run-argv" and res["gate"] == "gate:tests", res   # accepted, then the next gate
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert st["gate_status"] == {"gate:llm-review-medium": "accepted", "gate:tests": "pending"}
    assert vfy.verify_finalize(plan_dir, "s01", args=ARGS)["action"] == "error"   # tests still owed
    out = vfy.verify_run_argv(plan_dir, "s01", "gate:tests", args=ARGS)
    print(f"[accepted review, then failing pytest] action={out['action']} status={_status(plan_dir)}")
    assert out["action"] == "halted" and _status(plan_dir) == "BLOCKED"


def test_finalize_refuses_accepted_status_without_a_decision_record(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "forged", REVIEW)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["gate_status"]["gate:llm-review-medium"] = "accepted"
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    assert vfy.verify_finalize(plan_dir, "s01", args=ARGS)["action"] == "error"


def test_without_auto_nothing_changes(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "manual", REVIEW)
    ap.set_auto_mode(plan_dir, False)
    vfy.verify_begin(plan_dir, "s01")
    _write_attempt(plan_dir, 1, [_f("aaa", "medium")])
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium")["action"] == "rework"
    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01")
    _write_attempt(plan_dir, 2, [_f("aaa", "medium")])
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium")["action"] == "halted"


def test_one_plan_wide_stop_logs_one_auto_halt_across_resolves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import auto_dispatch as ad
    plan_dir = _plan(tmp_path / "resolve", REVIEW)
    monkeypatch.setattr(ad.ap, "get_auto_action_counts", lambda *a, **k: {"session_auto_actions": 99, "plan_auto_actions": 99})
    manifest = json.loads((plan_dir / "manifest.json").read_text())
    for _ in range(2):
        res = ad.resolve_auto_action(manifest, {"s01": "DOING"}, plan_dir=plan_dir)
        assert res is not None and res["action"] == "halted"
    assert [e["kind"] for e in _events(plan_dir, "auto_halt")] == ["budget_exhausted"]


# --------------------------------------------------------------------------- pure function rows
def _elig(recs, *, rule="default", restricted=()):   # the land guard allows only literal defaults
    rule = RULE if rule == "default" else rule
    restricted = None if restricted is None else frozenset(restricted)
    return ap.accept_open_eligibility({"gate:llm-review-medium": recs}, rule, restricted)


def test_eligibility_matrix_pure() -> None:
    ok = [{**_f("aaa", "medium"), "attempt": 1}, {**_f("bbb", "low"), "attempt": 1}]
    assert _elig(ok)["eligible"] is True
    assert _elig(ok, restricted=None)["eligible"] is False                       # path check unavailable
    assert _elig([{**_f("aaa", "medium"), "attempt": 1}], restricted={"src/parser.py"})["eligible"] is False
    assert _elig([{**_f("aaa", "medium", summary="token is printed"), "attempt": 1}])["eligible"] is False
    assert _elig([{**_f("aaa", "medium"), "attempt": 1, "tags": ["egress"]}])["eligible"] is False
    assert _elig([{**_f("aaa", "medium"), "attempt": 1}], rule="")["eligible"] is False   # rule number, no rule text
    for words in ("API key", "password", "private key", "token"):   # one keyword list for rules and finding text
        assert _elig([{**_f("aaa", "medium"), "attempt": 1}], rule=f"1. The {words} is written to a file.")["eligible"] is False, words
    assert _elig([{**_f("aaa", "medium"), "attempt": 1}, {**_f("aaa", "medium"), "attempt": 2, "reported_severity": "high"}])["eligible"] is False
    assert _elig([{**_f("aaa", "medium"), "attempt": 1, "evidence": "now exposes a password"}])["eligible"] is False
    assert _elig([{**_f("aaa", "medium", rule="none"), "attempt": 1}, {**_f("bbb", "low"), "attempt": 1}])["eligible"] is True
    assert _elig(None)["eligible"] is False                                       # not an LLM review gate / no ledger
    assert _elig([])["eligible"] is False                                         # missing history
    assert ap.accept_open_eligibility({}, RULE, frozenset())["eligible"] is False  # no attributed gate


# --------------------------------------------------------------------------- review round 3
def _ledger_file(plan_dir: Path) -> Path:
    import llm_review_ledger as lrl
    return lrl.ledger_path(plan_dir, "s01.medium.claude")


def _judged(tmp_path: Path, parsed: list[dict]) -> list[dict]:
    """The rows the real gate writes (lrl.judge) when a reviewer answers an attempt-1 ledger with `parsed`."""
    import llm_review_ledger as lrl
    scratch = tmp_path / "judge"
    _write_attempt(scratch, 1, [_f("aaa", "medium")])
    ctx = lrl.context(scratch, "s01.medium.claude", str(scratch), [], rule=RULE)
    return lrl.judge(ctx, parsed, rule_on=True)[2]


@pytest.mark.parametrize("sev", ["high", "critical"])
def test_reraised_as_high_by_prior_id_halts(tmp_path: Path, sev: str) -> None:
    plan_dir = _plan(tmp_path / sev, REVIEW)
    rows = _judged(tmp_path, [{"prior_id": "aaa", "prior": "open", "severity": sev, "rule": "1", "relation": "same",
                               "summary": "row count off by one, worse than first rated"}])
    assert len(rows) == 1 and rows[0]["severity"] == sev and rows[0]["status"] == "open"   # the follow-up came back serious ...
    res = _drive(plan_dir, rows)
    print(f"[re-raised by prior_id as {sev.upper()}] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and f"severity '{sev}'" in res["reason"], res   # ... the reviewer's current one halts
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)


def test_reraised_with_secret_wording_in_evidence_halts(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "evidence", REVIEW)
    rows = _judged(tmp_path, [{"prior_id": "aaa", "prior": "open", "severity": "medium", "rule": "1", "relation": "same",
                               "summary": "the miscounted row writes the API key into the log"}])
    res = _drive(plan_dir, rows)
    print(f"[re-raised with secret wording in evidence] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and "security/secret/egress/auth" in res["reason"], res


def test_accept_is_atomic_when_the_closeout_is_read_only(tmp_path: Path) -> None:
    plan_dir = _plan(tmp_path / "ro", REVIEW)
    co = plan_dir / "_closeouts" / "s01.json"
    try:   # the closeout is replaced atomically, so its FOLDER must be read-only to fail the write
        res = _drive(plan_dir, [_f("aaa", "medium")], before_last=lambda: co.parent.chmod(0o555))
    finally:
        co.parent.chmod(0o755)
    print(f"[read-only closeout] action={res['action']} not accepted because: {_why(res)}")
    assert res["action"] == "halted" and "closeout" in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)
    led = [json.loads(ln) for ln in _ledger_file(plan_dir).read_text().splitlines()]
    assert all(r.get("policy") != "followup" for r in led)
    assert "auto_accepted_open" not in (json.loads(co.read_text()).get("notes") or {})


def test_follow_up_key_differs_for_same_named_plans_in_two_repos(tmp_path: Path) -> None:
    import auto_accept_open as aao
    a, b = _plan(tmp_path / "repo-a", REVIEW), _plan(tmp_path / "repo-b", REVIEW)
    assert a.name == b.name
    ida, idb = aao.book_accept_followup(a, ["aaa"]), aao.book_accept_followup(b, ["bbb"])
    keys = [i["key"] for i in _followups(tmp_path)]
    assert ida and idb and ida != idb and len(set(keys)) == 2, keys
    assert all(k.startswith(f"{a.name}-") and k.endswith(":accepted-open") for k in keys), keys


def test_a_crashed_review_with_no_new_ledger_rows_is_not_accepted(tmp_path: Path) -> None:
    """The last round's reviewer exits non-zero and writes no ledger rows; the older ledger must not pass it."""
    plan_dir = _plan(tmp_path / "crash", REVIEW)
    led = _ledger_file(plan_dir)

    def crash() -> None:
        keep = [ln for ln in led.read_text().splitlines() if json.loads(ln).get("attempt") != 5]
        led.write_text("\n".join(keep) + "\n")
    res = _drive(plan_dir, [_f("aaa", "medium")], before_last=crash)
    print(f"[crashed review, no ledger rows this run] action={res['action']} reason={res.get('reason', '')[:160]}")
    assert res["action"] == "halted" and not _decisions(plan_dir, "breaker_accept_open"), res


def test_a_local_block_logs_no_halt_and_one_global_halt_logs_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import auto_dispatch as ad
    import auto_triage as at
    import run_state_io as rsi
    plan_dir = _plan(tmp_path / "local", REVIEW)
    verdict = {"action": "halt", "session": "s01", "rail": ap.RAIL_CIRCUIT_BREAKER, "reason": "local", "plan_wide_stop": False}
    monkeypatch.setattr(at, "evaluate_blocked_triage", lambda *a, **k: verdict)
    at.handle_apply_blocked(plan_dir, "s01", {"session": "s01", "result": "BLOCKED"})
    assert _events(plan_dir, "auto_halt") == []          # a local block does not stop the plan
    rsi.set_halt(plan_dir, "s01: verifier retries exhausted", "s01")   # set by a path that logs no auto_halt
    manifest = json.loads((plan_dir / "manifest.json").read_text())
    for _ in range(3):
        res = ad.resolve_auto_action(manifest, {"s01": "DOING"}, plan_dir=plan_dir)
        assert res is not None and res["action"] == "halted"
    halts = _events(plan_dir, "auto_halt")
    assert [h["kind"] for h in halts] == ["global_halt"], halts
    assert halts[0]["rail_no"] is None            # cause unknown: never counted as a Rails 1-4 stop


# --------------------------------------------------------------------------- RV-01 adversarial-review ledger
ADV_GATE = {"adversarial-review": {"kind": "skill", "skill": "adversarial-review"}}


def _adv_ledger_file(plan_dir: Path) -> Path:
    import llm_review_ledger as lrl
    return lrl.ledger_path(plan_dir, "s01.adversarial.skill")


def _claude_doc(findings_block: str, *, rule: str = "default: severity >= HIGH, confidence >= 0.6", extra: str = "") -> str:
    return (
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\n"
        "**Target**: session s01 diff\n**Models**: Codex + Claude (Opus)\n\n"
        f"### Verdict: NEEDS ATTENTION\nBlocking rule: {rule}\n\n"
        f"{findings_block}\n{extra}"
    )


def _codex_doc(findings_block: str, *, extra: str = "") -> str:
    return (
        f"## Findings\n\n{findings_block}\n\n"
        "## Open Questions\nNone.\n\n## Review Basis and Assumptions\nSession s01 diff.\n\n"
        "## Claude Handoff\n```text\nVerdict: material findings\n```\n"
        f"{extra}"
    )


def _drive_adv(plan_dir: Path, payloads: list[str | None], *, before_last=None) -> dict:
    """Drive `gate:adversarial-review` through `verify_record` across rounds."""
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    res: dict = {}
    for i, body in enumerate(payloads, 1):
        if i > 1:
            write_closeout(plan_dir, "s01")
            vfy.verify_begin(plan_dir, "s01", args=ARGS)
        rf: Path | None = None
        if body is not None:
            rf = plan_dir / f"_adv_r{i}.md"
            rf.write_text(body)
        if i == len(payloads) and before_last:
            before_last()
        res = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "failed",
                                result_file=str(rf) if rf else None, args=ARGS)
        if res.get("format_retry"):
            res = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "failed", str(rf), args=ARGS)
        if res["action"] != "rework":
            return res
    return res


@pytest.mark.parametrize("fmt,payload", [
    ("claude_dual_model_medium", _claude_doc(
        "### Consensus Findings\n\n"
        "**[MEDIUM] -- row count off by one** (Codex + Claude, confidence: 0.85)\n"
        "FID: m1\nScope: src/parser.py:7\nCodex evidence: counts header row\n"
        "Claude evidence: off by one\nRecommendation: skip header\n"
    )),
    ("claude_unique_low", _claude_doc(
        "### Codex-Unique Findings\n"
        "**[LOW] -- row count off by one** (Codex, confidence: 0.72)\n"
        "FID: m1\nScope: src/parser.py:7\nDetail: trailing whitespace counted\n"
    )),
    ("codex_material", _codex_doc(
        "### [material] row count off by one\n"
        "- **Evidence strength:** verified\n"
        "- **Location:** src/parser.py:7\n"
        "- **Criterion:** parser row count\n"
        "- **Evidence:** header counted as data row\n"
        "- **Consequence:** off by one\n"
    )),
    ("codex_minor", _codex_doc(
        "### [minor] formatting drift in parser\n"
        "- **Evidence strength:** verified\n"
        "- **Location:** src/parser.py:14\n"
        "- **Evidence:** extra blank line\n"
    )),
    ("json_medium", json.dumps({"findings": [
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "row count off by one"},
    ]})),
    ("claude_single_model_h4", (
        "### ADVERSARIAL REVIEW (Claude-only -- Codex unavailable)\n\n"
        "**Target**: session s01 diff\n**Depth**: STANDARD\n\n"
        "#### Findings\n\n"
        "**[MEDIUM] -- row count off by one**\n"
        "Lens: correctness\nFID: m1\nScope: src/parser.py:7\nEvidence: off by one\n"
    )),
    ("claude_with_nonblocking_followup", _claude_doc(
        "### Consensus Findings\n\n"
        "**[MEDIUM] -- row count off by one** (Codex + Claude, confidence: 0.85)\n"
        "FID: m1\nScope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### Follow-up list (non-blocking)\n"
              "**[LOW] -- minor comment drift** (Claude, confidence: 0.70)\n"
              "FID: f_low\nScope: src/parser.py:22\nEvidence: stale comment\n",
    )),
    ("claude_extensionless_makefile", _claude_doc(
        "### Consensus Findings\n\n"
        "**[MEDIUM] -- phony target missing** (Codex + Claude, confidence: 0.80)\n"
        "FID: m1\nScope: Makefile:12\nEvidence: missing .PHONY\n"
    )),
])
def test_adversarial_accept_all_three_formats_relabels_skill_ledger(tmp_path: Path, fmt: str, payload: str) -> None:
    plan_dir = _plan(tmp_path / fmt, ADV_GATE, rule=None)
    f1 = {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "row count off by one"}
    f2 = {"fid": "m2", "file": "src/parser.py", "line": 12, "severity": "medium", "summary": "extra blank row"}
    f3 = {"fid": "m3", "file": "src/parser.py", "line": 20, "severity": "low", "summary": "unused helper"}
    r1 = json.dumps({"findings": [f1, f2, f3]})
    r2 = json.dumps({"findings": [f1, f2], "resolved_fids": ["m3"]})
    r3 = json.dumps({"findings": [f1], "resolved_fids": ["m2"]})
    # Resolve m1 on round 4 if payload uses a fresh fingerprint (Codex/minor), else keep m1.
    if fmt.startswith("codex_"):
        plan_dir2 = _plan(tmp_path / f"{fmt}_pure", ADV_GATE, rule=None)
        vfy.verify_begin(plan_dir2, "s01", args=ARGS)
        st = json.loads((plan_dir2 / "_verify_state" / "s01.json").read_text())
        st["consolidation_done"] = True
        (plan_dir2 / "_verify_state" / "s01.json").write_text(json.dumps(st))
        res = _drive_adv(plan_dir2, [payload, payload, payload])
        plan_dir = plan_dir2
    else:
        res = _drive_adv(plan_dir, [r1, r2, r3, payload, payload])
    assert res["action"] == "passed", res
    assert res["accepted_open"]["gates"] == ["gate:adversarial-review"]
    led_file = _adv_ledger_file(plan_dir)
    assert led_file.exists()
    rows = [json.loads(ln) for ln in led_file.read_text().splitlines() if ln.strip()]
    assert any(r.get("kind") == "finding" and r.get("status") == "noted" and r.get("policy") == "followup" for r in rows)
    fin = vfy.verify_finalize(plan_dir, "s01", args=ARGS)
    assert fin["action"] == "done" and fin["final_status"] == "DONE"


@pytest.mark.parametrize("case,payload,why_substr", [
    ("claude_critical", _claude_doc(
        "### Consensus Findings\n\n**[CRITICAL] -- data loss on flush** (Codex + Claude, confidence: 0.95)\n"
        "Scope: src/parser.py:7\nEvidence: drops buffered rows\n"
    ), "severity 'critical'"),
    ("claude_high", _claude_doc(
        "### Claude-Unique Findings\n\n**[HIGH] -- unvalidated state transition** (Claude, confidence: 0.85)\n"
        "Scope: src/parser.py:7\nEvidence: skips lock\n"
    ), "severity 'high'"),
    ("codex_blocking", _codex_doc(
        "### [blocking] race in ledger writer\n"
        "- **Evidence strength:** verified\n- **Location:** src/parser.py:7\n- **Evidence:** concurrent write\n"
    ), "severity 'high'"),
    ("security_tag", json.dumps({"findings": [
        {"fid": "sec1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "header mismatch", "tags": ["egress"]},
    ]}), "security/secret/egress/auth"),
    ("security_category", json.dumps({"findings": [
        {"fid": "sec2", "file": "src/parser.py", "line": 7, "severity": "low", "summary": "header mismatch", "category": "authentication"},
    ]}), "security/secret/egress/auth"),
    ("security_evidence", _codex_doc(
        "### [material] header mismatch\n- **Location:** src/parser.py:7\n- **Evidence:** leaks api_key into debug log\n"
    ), "security/secret/egress/auth"),
    ("rail_blocking_rule", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- log format issue** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nRule: 2\nEvidence: writes raw line\n",
        rule=RULE,
    ), "condition 2, which names a Rails 1-4 subject"),
    ("multi_file_restricted_claude", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config mismatch** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7, .env:2\nEvidence: mismatch between parser and env\n"
    ), "restricted or unreadable path"),
    ("multi_file_restricted_codex", _codex_doc(
        "### [material] config mismatch\n- **Location:** src/parser.py:7, settings.json:1\n- **Evidence:** mismatch\n"
    ), "restricted or unreadable path"),
    ("unique_missing_scope", _claude_doc(
        "### Codex-Unique Findings\n**[MEDIUM] -- missing scope path** (Codex, confidence: 0.80)\nDetail: no scope line\n"
    ), "wrote no complete ledger attempt"),
    ("owner_calls_present", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n",
        extra="\n### Owner calls\nowner call: confirm whether retry cap should be raised\n",
    ), "wrote no complete ledger attempt"),
    ("conflicts_present", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n",
        extra="\n### Conflicts\nCodex says fail closed; Claude says warn only.\n",
    ), "wrote no complete ledger attempt"),
    ("conflicts_bracketed", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n",
        extra="\n### Conflicts\n[Codex says block, Claude says pass]\n",
    ), "wrote no complete ledger attempt"),
    ("conflicts_fenced", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n",
        extra="\n### Conflicts\n```text\nCodex says block, Claude says pass\n```\n",
    ), "wrote no complete ledger attempt"),
    ("owner_calls_colon_bullet", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n",
        extra="\n### Owner calls:\n- owner call: decide whether to proceed\n",
    ), "wrote no complete ledger attempt"),
    ("reviewer_status_accepted", json.dumps({"findings": [
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "off by one", "status": "accepted"},
    ]}), "wrote no complete ledger attempt"),
    ("malformed_claude_high_heading", _claude_doc(
        "### Consensus Findings\n\n**[HIGH]** -- lost row\nScope: src/parser.py:3\n\n"
        "**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n"
    ), "wrote no complete ledger attempt"),
    ("malformed_paren_high_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n\n"
        "**(HIGH) - lost update**\nScope: src/parser.py:9\n"
    ), "wrote no complete ledger attempt"),
    ("malformed_codex_blocking_heading", _codex_doc(
        "### [material] off by one\n- **Location:** src/parser.py:7\n- **Evidence:** off by one\n\n"
        "### **(blocking) lost update**\n- **Location:** src/parser.py:9\n"
    ), "wrote no complete ledger attempt"),
    ("multiple_json_fences", (
        "```json\n" + json.dumps([{"fid": "h1", "file": "src/parser.py", "line": 3, "severity": "high", "summary": "race"}]) + "\n```\n\n"
        "```json\n" + json.dumps([{"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("duplicate_tags_overwrite", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nTags: egress\nTags: parser\n"
    ), "wrote no complete ledger attempt"),
    ("duplicate_rule_overwrite", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nRule: 2\nRule: 1\n", rule=RULE,
    ), "wrote no complete ledger attempt"),
    ("duplicate_scope_overwrite", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: settings.json:7\nScope: src/a.py:2\n"
    ), "wrote no complete ledger attempt"),
    ("json_dict_tags", json.dumps({"findings": [
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "off by one", "tags": {"egress": True}},
    ]}), "wrote no complete ledger attempt"),
    ("json_extra_why_security", json.dumps({"findings": [
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "off by one", "why": "leaks api_key into log"},
    ]}), "security/secret/egress/auth"),
    ("codex_fenced_security_evidence", _codex_doc(
        "### [material] off by one\n- **Location:** src/parser.py:7\n- **Evidence:**\n```text\nleaks api_key\n```\n"
    ), "security/secret/egress/auth"),
    ("json_files_array_comma_restricted", json.dumps({"findings": [
        {"fid": "m1", "files": ["src/a.py:1,settings.json:2"], "severity": "medium", "summary": "config drift"},
    ]}), "restricted or unreadable path"),
])
def test_adversarial_fail_closed_halts(tmp_path: Path, case: str, payload: str, why_substr: str) -> None:
    plan_dir = _plan(tmp_path / case, ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    res = _drive_adv(plan_dir, [payload, payload, payload])
    assert res["action"] == "halted" and why_substr in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)


def test_adversarial_accept_requires_current_complete_policy_preserving_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale ledger, interrupted write (no surface), omitted prior HIGH, and atomic _undo rollback."""
    # 1. Stale pre-existing ledger on disk cannot satisfy _ran_this_pass when current verify_record is unparseable.
    p_stale = _plan(tmp_path / "stale", ADV_GATE, rule=None)
    led = _adv_ledger_file(p_stale)
    led.parent.mkdir(parents=True, exist_ok=True)
    led.write_text(
        json.dumps({"kind": "finding", "attempt": 1, "fid": "m1", "file": "src/parser.py", "line": 7,
                    "severity": "medium", "reported_severity": "medium", "summary": "old", "status": "open"}) + "\n"
        + json.dumps({"kind": "surface", "attempt": 1, "hashes": {}, "result_sha256": "deadbeef"}) + "\n"
    )
    vfy.verify_begin(p_stale, "s01", args=ARGS)
    st = json.loads((p_stale / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (p_stale / "_verify_state" / "s01.json").write_text(json.dumps(st))
    res_stale = _drive_adv(p_stale, ["unparseable prose", "unparseable prose", "unparseable prose"])
    assert res_stale["action"] == "halted" and "wrote no complete ledger attempt" in res_stale["reason"], res_stale
    assert not _decisions(p_stale, "breaker_accept_open")

    # 2. Interrupted write (surface row stripped before accept) halts.
    p_torn = _plan(tmp_path / "torn", ADV_GATE, rule=None)
    vfy.verify_begin(p_torn, "s01", args=ARGS)
    st = json.loads((p_torn / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (p_torn / "_verify_state" / "s01.json").write_text(json.dumps(st))
    ok_med = json.dumps({"findings": [{"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "row off by one"}]})

    # Corrupt after verify_record writes attempt 3 by monkeypatching _append_attempt to omit surface on last call.
    import adversarial_ledger as advl
    orig_append = advl._append_attempt
    calls = {"n": 0}

    def torn_append(path: Path, rows: list[dict], attempt: int, sha: str, rule_text: str) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in rows))
            return
        orig_append(path, rows, attempt, sha, rule_text)

    with monkeypatch.context() as mp:
        mp.setattr(advl, "_append_attempt", torn_append)
        res_torn = _drive_adv(p_torn, [ok_med, ok_med, ok_med])
    assert res_torn["action"] == "halted" and "wrote no complete ledger attempt" in res_torn["reason"], res_torn

    # 3. Omitted prior HIGH stays OPEN across rounds and halts auto-accept.
    p_omit = _plan(tmp_path / "omit_high", ADV_GATE, rule=None)
    vfy.verify_begin(p_omit, "s01", args=ARGS)
    st = json.loads((p_omit / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (p_omit / "_verify_state" / "s01.json").write_text(json.dumps(st))
    high_r1 = json.dumps({"findings": [
        {"fid": "h1", "file": "src/parser.py", "line": 3, "severity": "high", "summary": "buffer overflow"},
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "row off by one"},
    ]})
    res_omit = _drive_adv(p_omit, [high_r1, ok_med, ok_med])
    assert res_omit["action"] == "halted" and "severity 'high'" in res_omit["reason"], res_omit
    assert not _decisions(p_omit, "breaker_accept_open")

    # 4. Atomic _undo rollback on <sid>.adversarial.skill when post-relabel log_event raises OSError.
    p_undo = _plan(tmp_path / "undo_adv", ADV_GATE, rule=None)
    vfy.verify_begin(p_undo, "s01", args=ARGS)
    st = json.loads((p_undo / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (p_undo / "_verify_state" / "s01.json").write_text(json.dumps(st))
    import run_state_io as rsi
    orig_log = rsi.log_event

    def fail_accept_event(plan_dir, event, *a, **k):
        if event == "auto_accept_open":
            raise OSError("disk full on event log")
        return orig_log(plan_dir, event, *a, **k)

    with monkeypatch.context() as mp:
        mp.setattr(rsi, "log_event", fail_accept_event)
        res_undo = _drive_adv(p_undo, [ok_med, ok_med, ok_med])
    assert res_undo["action"] == "halted" and "the accept was undone" in res_undo["reason"], res_undo
    assert not _decisions(p_undo, "breaker_accept_open")
    led_rows = [json.loads(ln) for ln in _adv_ledger_file(p_undo).read_text().splitlines() if ln.strip()]
    latest_m1 = [r for r in led_rows if r.get("fid") == "m1"][-1]
    assert latest_m1["status"] == "open" and latest_m1.get("accept_undone") is True
    assert "auto_accepted_open" not in (json.loads((p_undo / "_closeouts" / "s01.json").read_text()).get("notes") or {})


def test_the_suite_never_books_in_the_owners_real_list() -> None:
    """conftest sets it for every test; two tests without it left 400 items in the real list."""
    assert os.environ["FOLLOWUP_LEDGER"] and ".gearbox-state" not in os.environ["FOLLOWUP_LEDGER"]
