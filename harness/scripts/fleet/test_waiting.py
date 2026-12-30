"""waiting.py: the piling counters, the closed plans with their reason, and alert ages."""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import waiting  # noqa: E402


@pytest.fixture
def snap():
    return json.loads((HERE / "fixtures" / "snapshot.realistic.json").read_text())


def test_closed_plans_show_their_reason_and_absent_reasons_show_nothing(snap):
    assert waiting.closed_block(snap) == ""
    snap["plans"][0]["closed_reason"] = "the work moved to <another> plan"
    html = waiting.closed_block(snap)
    assert "1 plans closed" in html and "the work moved to &lt;another&gt; plan" in html


# --------------------------------------------------------------------------
# piling_block: a left_behind row's `items` must reach the page (ACT-07, s12)
# --------------------------------------------------------------------------
def test_piling_names_a_planted_unused_skill_behind_a_fold_not_only_the_count(snap):
    snap["left_behind"] = [{"source": "skills", "text": "1 skills never fired in 30 days",
                             "count": 1, "items": ["planted-unused-skill"]}]
    html = waiting.piling_block(snap)
    assert "planted-unused-skill" in html          # the name, not only "1"
    assert "<details" in html and "<ul>" in html


def test_a_piling_row_with_no_items_renders_exactly_as_before(snap):
    row = {"source": "misroutes", "text": "1 MISROUTES.md entry", "count": 1, "fix_command": None}
    snap["left_behind"] = [row]
    html = waiting.piling_block(snap)
    assert html.count("<details") == 1 and "<ul>" not in html
    assert "<li><span>1 MISROUTES.md entry</span><em>1</em></li>" in html


def test_piling_item_names_are_escaped(snap):
    snap["left_behind"] = [{"source": "skills", "text": "x", "count": 1,
                             "items": ["<script>alert(1)</script>"]}]
    html = waiting.piling_block(snap)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# --------------------------------------------------------------------------
# One timestamp must not take the whole page down (land re-gate)
# --------------------------------------------------------------------------
def test_alert_age_days_never_raises_on_a_timezone_free_timestamp():
    """Its docstring promises "never raises", and the subtraction sat one line
    OUTSIDE the handler: a naive `first_seen` — which the schema's plain "string"
    permits — raised TypeError against an aware `generated_at`, and the caller is
    the page render, so every row went with it. The control proves the arithmetic
    still works, or this test would pass on a function that always returns None."""
    import alerts
    aware = "2026-09-21T00:00:00+00:00"
    assert alerts.alert_age_days({"first_seen": "2026-09-01T00:00:00+00:00"}, aware) == 20.0
    assert alerts.alert_age_days({"first_seen": "2026-09-01T00:00:00"}, aware) is None
    assert alerts.alert_age_days({"first_seen": aware}, "2026-09-21T00:00:00") is None
    assert alerts.alert_age_days({}, aware) is None
