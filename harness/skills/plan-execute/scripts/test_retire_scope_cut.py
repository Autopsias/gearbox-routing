"""A scope cut must leave the plan a way to land."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_mutate as pm  # noqa: E402
from test_plan_mutate import _sessions, _status  # noqa: E402
from test_shipping import make_plan  # noqa: E402


def test_retire_cascade_refuses_to_take_the_acceptance_review(tmp_path):
    """BLOCK — land needs the review's report, so a cascaded scope cut could never land."""
    sessions = _sessions()
    sessions[2]["acceptance_review"] = True
    plan = str(make_plan(tmp_path, sessions))
    with pytest.raises(pm.MutationError, match="acceptance review.*--drop-dependency"):
        pm.retire_session(plan, "s01", reason="scope cut", cascade=True)
    assert _status(plan, "s01") == "TODO"
    for sid in ("s01", "s02"):
        pm.retire_session(plan, sid, reason="scope cut", drop_dependency=True)
    assert _status(plan, "s03") == "TODO"
