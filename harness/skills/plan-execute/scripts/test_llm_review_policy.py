"""llm_review_policy: the canary flags only ever LOWER a block, never touch a prior, and are off by default."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import codex_review_backend as B  # noqa: E402
import llm_review_gate as g  # noqa: E402
import llm_review_ledger as L  # noqa: E402
import llm_review_policy as P  # noqa: E402

F_DELTA = {"file": "fix.py", "line": 3, "severity": "high", "summary": "new bug in the fix"}
F_FIRST = {"file": "orig.py", "line": 9, "severity": "high", "summary": "bug in the original work",
           "repro": "pytest t.py::test_x fails"}
PRIOR = {"fid": "p1", "file": "orig.py", "severity": "high", "summary": "old", "status": "open"}


def recs(*findings, new_in="delta"):
    return [{"kind": "finding", "fid": L.fingerprint(f), "severity": f["severity"], "file": f["file"],
             "line": f["line"], "summary": f["summary"], "status": "open", "new_in": new_in} for f in findings]


def args(stop=0, repro=False, rule=0):
    return NS(stop_after_round=stop, require_repro=repro, blocking_rule=rule)


def test_off_by_default_changes_nothing():
    led = mkled(4)
    r = recs(F_DELTA)
    assert P.apply(args(), led, [F_DELTA], r, True) == (True, r, [])
    assert P.prompt_extra(args()) == ""


def mkled(attempt, delta=("fix.py",), priors=()):
    return NS(attempt=attempt, priors=list(priors), delta=set(delta))


def test_stop_round_moves_only_new_fix_code_findings_after_the_round():
    r = recs(F_DELTA)
    assert P.apply(args(stop=2), mkled(2), [F_DELTA], r, True)[0] is True  # round 2: still blocks
    r = recs(F_DELTA)
    fail, out, moved = P.apply(args(stop=2), mkled(3), [F_DELTA], r, True)
    assert fail is False and out[0]["status"] == "noted" and out[0]["policy"] == "followup" and moved
    r = recs(F_FIRST, new_in="outside")  # original work still blocks after the stop round
    assert P.apply(args(stop=2), mkled(3), [F_FIRST], r, True)[0] is True


def test_a_reviewer_delta_tag_outside_the_gates_delta_still_blocks():
    r = recs(F_FIRST, new_in="delta")  # orig.py is NOT in the gate's own delta; the tag is the reviewer's
    fail, out, moved = P.apply(args(stop=2), mkled(3), [F_FIRST], r, True)
    assert fail is True and out[0]["status"] == "open" and moved == []


def test_open_prior_always_blocks():
    r = [dict(PRIOR, kind="finding", new_in="delta")]
    assert P.apply(args(stop=1, repro=True), mkled(5, priors=[PRIOR]), [], r, True)[0] is True


def test_require_repro_labels_but_never_clears_a_block():
    r = recs(F_DELTA, new_in="first")  # no repro: a reviewer told to omit it must not clear the block
    fail, out, moved = P.apply(args(repro=True), mkled(1), [F_DELTA], r, True)
    assert fail is True and out[0]["status"] == "open" and out[0]["policy"] == "unproven"
    r = recs(F_FIRST, new_in="first")
    assert P.apply(args(repro=True), mkled(1), [F_FIRST], r, True)[2] == []  # has repro
    assert "repro" in P.prompt_extra(args(repro=True)) and "STILL blocking" in P.report(moved)


def test_two_findings_of_one_round_with_one_fid_keep_the_open_one():
    twin = {"file": "x.py", "severity": "high", "summary": "same words"}
    ctx = NS(attempt=1, priors=[], delta=set(), hashes={})
    for pair in ([{**twin, "rule": "1"}, {**twin, "rule": "none"}], [{**twin, "rule": "none"}, {**twin, "rule": "1"}]):
        fail, _, out = L.judge(ctx, pair, rule_on=True)
        assert fail is True and L.latest_by_id(out)[L.fingerprint(twin)]["status"] == "open"


def test_gate_cli_accepts_the_flags():
    a = g._parse_args(["--level", "medium", "--stop-after-round", "2", "--require-repro"])
    assert a.stop_after_round == 2 and a.require_repro is True
    assert g._parse_args(["--level", "low"]).stop_after_round == 0


@pytest.mark.parametrize("attempt, change, sid, blocks", [
    (3, {"impact": "normal-use"}, "s02", False),
    (3, {"impact": "edge"}, "s02", False),
    (2, {"impact": "normal-use"}, "s02", True),   # the second review still blocks
    (3, {"impact": "leak"}, "s02", True),
    (3, {"impact": "data-loss"}, "s02", True),
    (3, {"impact": "attack"}, "s02", True),
    (3, {"impact": None}, "s02", True),
    (3, {"impact": "harmless"}, "s02", True),
    (3, {"impact": "normal-use", "severity": "critical"}, "s02", True),
    (3, {"impact": "normal-use"}, "land", True),  # no later review stands behind land
])
def test_stop_round_under_a_blocking_rule(attempt, change, sid, blocks):
    r = [{**recs(F_DELTA)[0], "rule": "1", **change}]
    a = NS(**vars(args(stop=2, rule="1. x")), session=sid)
    fail, out, moved = P.apply(a, mkled(attempt), [F_DELTA], r, True)
    assert fail is blocks and bool(moved) is not blocks
    assert out[0]["status"] == ("open" if blocks else "noted")


def test_every_field_the_gate_reads_can_reach_it_from_codex():
    """The answer format refused `impact`, so 437 of 437 later findings had none."""
    item = json.loads(B.SCHEMA.read_text(encoding="utf-8"))["properties"]["findings"]["items"]
    assert {"rule", "impact"} <= set(item["required"]) and P.MOVABLE_IMPACT < set(item["properties"]["impact"]["enum"])
    assert [k for k in item["required"] if f'"{k}"' not in B.contract(["a.py"])] == []
    f = {"file": "a.py", "line": 1, "severity": "high", "title": "t", "why": "w.", "rule": "1", "impact": "edge"}
    got = L.findings_array(B.adapt({"findings": [f]}, ["a.py"], None, "medium"))
    assert got[0]["impact"] == "edge" and L.rule_noted(got[0])


@pytest.mark.parametrize("said, status, words", [
    ({"id": "p1", "status": "open", "evidence": "line 9 still drops the error"}, "open", "line 9 still drops the error"),
    ({"id": "p1", "status": "fixed", "evidence": "line 9 raises now"}, "fixed", "line 9 raises now"),
    (None, "open", "not addressed by the reviewer"),
])
def test_the_reason_for_an_old_finding_reaches_the_worker(said, status, words):
    """Codex answered `open` with a reason 36 times; the record said it had not answered."""
    p = {**PRIOR, "kind": "finding", "attempt": 1, "rule": "1", "line": 9}
    led = NS(attempt=2, priors=[p], records=[p], delta={"orig.py"}, hashes={"orig.py": "h"}, accepted=[])
    text = B.adapt({"findings": [], "priors": [said] if said else []}, ["orig.py"], led, "medium")
    fail, _, out = L.judge(led, L.findings_array(text), rule_on=True)
    assert [r["status"] for r in out] == [status] and words in out[0]["evidence"] and fail is (status == "open")
