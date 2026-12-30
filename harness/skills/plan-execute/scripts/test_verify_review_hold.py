"""The first verify pass hears every reviewer (verify_hold).

On s01 of a-correctness-goal-for-repo-health the adversarial review first ran after four
medium-review rounds. On the FIRST pass a failed review gate is now held while the pass's
other review gates run, so one rework carries every reviewer's findings.

Run: pytest skills/plan-execute/scripts/test_verify_review_hold.py -q
"""
import json
from pathlib import Path

import pytest

import verify as vfy
from test_verify import _begin_doing, _verify_sess, make_plan, write_closeout

GATE_TWO_REVIEWS = {
    "med": {"kind": "argv", "argv": ["sh", "-c", "echo 'finding A from med'; exit 1",
                                     "llm_review_gate.py"]},
    "rev": {"kind": "skill", "skill": "code-review", "args": ""},
}


def _two_review_plan(tmp_path):
    plan_dir = make_plan(tmp_path, [_verify_sess(["med", "rev"], max_rework=2)],
                         gates=GATE_TWO_REVIEWS)
    write_closeout(plan_dir, "s01")
    _begin_doing(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01")
    return plan_dir


@pytest.mark.parametrize("rev_status", ["failed", "done"])
def test_first_pass_holds_a_review_failure_until_every_review_ran(tmp_path, rev_status):
    plan_dir = _two_review_plan(tmp_path)
    held = vfy.verify_run_argv(plan_dir, "s01", "gate:med")
    assert held["action"] != "rework", held                 # not charged yet: rev runs next
    assert "rev" in json.dumps(held), held
    assert held["failed_gate"] == "gate:med" and next(iter(held)) == "failed_gate"   # the failure is said first
    result = tmp_path / "rev.txt"
    result.write_text("finding B from rev")
    out = vfy.verify_record(plan_dir, "s01", "gate:rev", rev_status, str(result))
    assert out["action"] == "rework", out
    fb = Path(out["feedback_file"]).read_text()
    assert "finding A from med" in fb
    assert ("finding B from rev" in fb) is (rev_status == "failed")
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert st["rework_count"] == 1                          # ONE rework for both reviewers
    assert st["gate_status"]["gate:med"] == "failed" and "deferred" not in st
    ev = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines()]
    assert [e["gate"] for e in ev if e["event"] == "verify_review_deferred"] == ["gate:med"]


def test_a_fix_round_still_stops_at_the_first_failed_review(tmp_path):
    plan_dir = _two_review_plan(tmp_path)
    vfy.verify_run_argv(plan_dir, "s01", "gate:med")
    vfy.verify_record(plan_dir, "s01", "gate:rev", "failed", None)   # pass 1 -> rework 1
    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01")
    out = vfy.verify_run_argv(plan_dir, "s01", "gate:med")
    assert out["action"] == "rework", out                   # control: no hold after pass 1
