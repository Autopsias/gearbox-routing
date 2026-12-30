"""A session must not receive another session's work after a reorder."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_plan as bp  # noqa: E402
from test_route_at_dispatch_build import _V8  # noqa: E402


@pytest.fixture
def plan():
    spec = copy.deepcopy(_V8)
    for session, item in zip(spec["sessions"], spec["items"]):
        session["title"] = item["title"]
    return spec


def test_reject_swapped_context_before_writing(plan, tmp_path):
    a, b = plan["sessions"]
    a["items"], b["items"] = b["items"], a["items"]
    with pytest.raises(ValueError, match="s01.*it-2.*s02.*it-1"):
        bp.build(plan, tmp_path / "bad")
    assert not (tmp_path / "bad" / "PLAN.html").exists()
    a["items"], b["items"] = b["items"], a["items"]
    plan["items"].reverse()
    bp.build(plan, tmp_path / "good")
    context = (tmp_path / "good" / "sessions" / "s01.context.md").read_text()
    assert "src/a.py" in context


def test_one_way_match_is_not_a_swap(plan):
    plan["sessions"][0]["title"] = "IT-2"
    plan["sessions"][1]["title"] = "Integration"
    bp.validate_spec(plan)


def test_multiple_items_are_not_a_swap(plan):
    a, b = plan["sessions"]
    a["items"], b["items"] = ["it-2", "it-1"], ["it-1"]
    bp.validate_spec(plan)


def test_ambiguous_item_title_is_not_a_swap(plan):
    a, b = plan["sessions"]
    a["items"], b["items"] = b["items"], a["items"]
    plan["items"].append(dict(plan["items"][0], id="it-3"))
    plan["infographic"]["phases"][0]["items"].append("it-3")
    plan["sessions"].append(dict(a, id="s03", title="Extra", items=["it-3"]))
    bp.validate_spec(plan)
