"""Regression tests for plan_mutate.in_flight_state with terminal sessions."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import article_block as ab  # noqa: E402
import plan_mutate as pm  # noqa: E402
from test_plan_mutate import _sessions  # noqa: E402
from test_shipping import make_plan  # noqa: E402


def test_in_flight_state_ignores_terminal_sessions_with_rework_verify(tmp_path):
    """REGRESSION — `mark-done --force` left `_verify_state/<sid>.json`
    at `outcome: "rework"` while `PLAN.html` recorded `DONE`, blocking `add-session`
    (including `land-repair` `lr1`). Terminal sessions with valid JSON verify state
    are no longer mid-flight; non-terminal sessions and corrupt JSON are still caught.
    """
    plan = str(make_plan(tmp_path, _sessions()))
    vs = Path(plan) / pm.VERIFY_STATE_DIR
    vs.mkdir(exist_ok=True)
    ab.apply_mutation(Path(plan) / "PLAN.html", "s02", status="DONE", note="mark-done --force")
    (vs / "s02.json").write_text(json.dumps({"session_id": "s02", "outcome": "rework"}))

    assert pm.in_flight_state(plan)["verify"] == []
    pm._refuse_if_state_in_flight(plan, "add-session")

    # KNOWN POSITIVE 1: non-terminal session with rework verify is still mid-flight.
    ab.apply_mutation(Path(plan) / "PLAN.html", "s03", status="PARTIAL", note="rework pending")
    (vs / "s03.json").write_text(json.dumps({"session_id": "s03", "outcome": "rework"}))
    assert pm.in_flight_state(plan)["verify"] == ["s03"]
    with pytest.raises(pm.MutationError, match="mid-flight"):
        pm._refuse_if_state_in_flight(plan, "add-session")

    # KNOWN POSITIVE 2: corrupt/unreadable JSON is still caught even on a terminal session.
    (vs / "s03.json").unlink()
    (vs / "s02.json").write_text("{not json")
    assert pm.in_flight_state(plan)["verify"] == ["s02"]
