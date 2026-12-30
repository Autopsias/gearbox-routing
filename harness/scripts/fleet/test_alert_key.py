"""alert_key.py: the one stable identity an alert keeps across snapshots."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import alert_key  # noqa: E402


def _plan_alert(plan, severity, text):
    return {"source": "plans", "severity": severity, "repo": "r", "plan": plan,
            "text": "%s: %s" % (plan, text), "fix_command": None}


def test_one_plans_three_alerts_get_three_different_keys():
    a = _plan_alert("p1", "act", "blocked")
    b = _plan_alert("p1", "warn", "its lock is held by a dead process")
    c = _plan_alert("p1", "warn", "plan files could not be read")
    keys = {alert_key.alert_key(a), alert_key.alert_key(b), alert_key.alert_key(c)}
    assert len(keys) == 3


def test_a_count_inside_the_text_does_not_change_the_key():
    a = _plan_alert("p1", "act", "3 sessions blocked")
    b = _plan_alert("p1", "act", "7 sessions blocked")
    assert alert_key.alert_key(a) == alert_key.alert_key(b)


def test_slot_s1_and_slot_s2_collapse_to_the_same_base_key():
    # alert_key() normalises a count OUT of the text, so "slot s1" and "slot s2"
    # share a base key on purpose — snapshot.py's ordinal suffix (#2, #3, ...) is
    # what tells two same-key alerts in one snapshot apart. See test_snapshot.py.
    a = {"source": "govrun", "severity": "warn", "text": "slot s1 is stuck", "fix_command": None}
    b = {"source": "govrun", "severity": "warn", "text": "slot s2 is stuck", "fix_command": None}
    assert alert_key.alert_key(a) == alert_key.alert_key(b)


def test_filename_holds_no_slash():
    key = alert_key.alert_key(_plan_alert("router-atlas-00/2026-06-05", "act", "blocked"))
    name = alert_key.alert_key_filename(key)
    assert "/" not in name and name.endswith(".json") and len(name) == len("0" * 16 + ".json")
