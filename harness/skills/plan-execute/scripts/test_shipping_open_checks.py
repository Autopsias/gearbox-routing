"""Work whose checks have not passed is not shipped.

2026-12-24, repo-health-full-remediation s16: the orchestrator ran `ship-begin` while the
review had just asked for a repair, and the unreviewed work was committed."""
import json

import article_block as ab
import pytest
import shipping as shp
from test_shipping import make_plan, write_closeout
from verify_paths import verify_state_path


def _plan(tmp_path, status, **session):
    plan_dir = make_plan(tmp_path, [{"id": "s01", "title": "S1", "model": "Sonnet", "items": ["w-01"],
                                     "prompt": "do", "post_session": {"git": "commit"}, **session}])
    write_closeout(plan_dir, "s01")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status=status)
    return plan_dir


@pytest.mark.parametrize("outcome,status,held", [
    ("rework", "PARTIAL", True), (None, "DOING", True),
    ("passed", "DOING", True),  # the gates passed, verify-finalize has not run
    ("passed", "DONE", False), ("rework", "DONE", False)])  # last one: the owner forced it
def test_work_with_open_checks_is_not_shipped(tmp_path, outcome, status, held):
    plan_dir = _plan(tmp_path, status)
    path = verify_state_path(plan_dir, "s01")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"outcome": outcome}))
    assert (shp.ship_begin(plan_dir, "s01")["action"] == "deferred") is held


def test_declared_checks_that_never_started_hold_the_work(tmp_path):
    plan_dir = _plan(tmp_path, "PARTIAL", verify={"require_evidence": True})
    assert shp.ship_begin(plan_dir, "s01")["reason"] == "verify:PARTIAL"


def test_no_checks_owed_ships(tmp_path):
    assert shp.ship_begin(_plan(tmp_path, "PARTIAL"), "s01")["action"] != "deferred"
