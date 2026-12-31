"""snapshot.py: the frozen schema refuses a broken snapshot, and a failing collector
empties only its own sections, raises one act alert and is named in collector_failures."""

import json
import sys
from pathlib import Path

import jsonschema
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Loaded before a test plants a fake collect_alerts: these three import names from the real one.
import collect_left_behind  # noqa: E402, F401
import collect_main_ci  # noqa: E402, F401
import collect_vision  # noqa: E402, F401
import snapshot  # noqa: E402

FIXTURE = HERE / "fixtures" / "snapshot.realistic.json"
PLANTED = {
    "collect_plans": "def collect(config):\n"
                     "    return {'repos': [{'name': 'r', 'path': '/r', 'kind': 'dev', 'plan_count': 0,\n"
                     "        'active_count': 0, 'needs_attention_count': 0, 'stale_count': 0, 'error': None}]}\n",
    "collect_subscription": "def collect(config):\n    raise RuntimeError('planted crash')\n",
    "collect_api_spend": "raise ImportError('planted import failure')\n",
    "collect_alerts": "def collect(config):\n"
                      "    assert config['snapshot']['repos'][0]['name'] == 'r'\n"
                      "    return {'alerts': [{'source': 'brain', 'severity': 'info', 'text': 'ok',\n"
                      "        'fix_command': None}], 'left_behind': []}\n",
}


def test_the_schema_has_no_address_of_its_own():
    """With a relative "$id", jsonschema 4.10 (the package of Ubuntu 24.04) looks for each "$ref" at a wrong address, and no snapshot is written."""
    assert "$id" not in snapshot.load_schema()


def test_realistic_fixture_matches_the_schema():
    snap = json.loads(FIXTURE.read_text())
    jsonschema.Draft202012Validator(snapshot.load_schema()).validate(snap)
    assert {d["kind"] for d in snap["decisions"]} == set(snapshot.KINDS)
    assert sum(p["stale"] for p in snap["plans"]) >= 2


@pytest.mark.parametrize("section", sorted(snapshot.EMPTY) + ["generated_at"])
def test_schema_refuses_a_snapshot_missing_a_section(section):
    snap = json.loads(FIXTURE.read_text())
    del snap[section]
    with pytest.raises(jsonschema.ValidationError, match=section):
        jsonschema.Draft202012Validator(snapshot.load_schema()).validate(snap)


def test_schema_refuses_a_non_mutating_option_with_a_runnable_command():
    snap = json.loads(FIXTURE.read_text())
    validator = jsonschema.Draft202012Validator(snapshot.load_schema())
    reject = next(o for d in snap["decisions"] for o in d["options"] if o["copy_command"])
    assert reject["mutates"] is False and reject["command"] is None
    validator.validate(snap)  # known negative: the shipped shape passes
    reject["command"] = reject["copy_command"]
    with pytest.raises(jsonschema.ValidationError, match="None was expected|not of type 'null'"):
        validator.validate(snap)


@pytest.fixture
def planted(tmp_path, monkeypatch):
    def plant(modules):
        for name, body in modules.items():
            (tmp_path / f"{name}.py").write_text(body)
            monkeypatch.delitem(sys.modules, name, raising=False)
        monkeypatch.syspath_prepend(str(tmp_path))
    return plant


def test_failing_collectors_empty_their_sections_and_are_named(planted, tmp_path, capsys):
    planted(PLANTED)
    config = tmp_path / "fleet.config.json"
    config.write_text(json.dumps({"run_py": "/nonexistent/run.py", "repos": []}))
    out = tmp_path / "out" / "snapshot.json"
    assert snapshot.main(["--config", str(config), "--out", str(out)]) == 0

    assert "RuntimeError: planted crash" in capsys.readouterr().out  # the job log keeps the reason
    snap = json.loads(out.read_text())
    assert snap["collector_failures"] == ["collect_subscription", "collect_api_spend"]
    assert snap["subscription_usage"] == {} and snap["api_spend"] == {}
    collector_alerts = [a for a in snap["alerts"] if a["source"] == "collector"]
    assert [a["severity"] for a in collector_alerts] == ["act", "act"]
    assert "collect_subscription" in collector_alerts[0]["text"]
    assert "collect_api_spend" in collector_alerts[1]["text"]
    # The collectors that worked still contributed, in order.
    assert snap["repos"][0]["name"] == "r"
    # first_seen rides along (stamped by build()), so match on the other fields.
    assert any(a["source"] == "brain" and a["severity"] == "info" and a["text"] == "ok"
               and a["fix_command"] is None and a.get("first_seen") for a in snap["alerts"])
    assert sorted(p.name for p in out.parent.iterdir()) == ["snapshot.json"]  # no temp file left


def test_output_the_schema_refuses_counts_as_a_failure(planted):
    planted({**PLANTED,
             "collect_subscription": "def collect(config):\n    return {'subscription_usage': []}\n",
             "collect_api_spend": "def collect(config):\n    return {}\n"})
    snap = snapshot.build({"repos": []})
    assert snap["collector_failures"] == ["collect_subscription"]
    assert snap["subscription_usage"] == {}


# --------------------------------------------------------- first_seen carry-forward

def _alert(text, severity="act", **extra):
    return {"source": "plans", "severity": severity, "text": text, "fix_command": None, **extra}


@pytest.fixture
def no_history(tmp_path, monkeypatch):
    """PREVIOUS_PATH points at a fresh tmp file for every test — never the real
    machine's ~/.gearbox-state/fleet/snapshot.json."""
    monkeypatch.setattr(snapshot, "PREVIOUS_PATH", tmp_path / "previous.json")
    return tmp_path / "previous.json"


def test_a_persisting_alert_keeps_its_first_seen_date(no_history):
    prev = [dict(_alert("slot s1 wedged"), first_seen="2026-08-01T00:00:00+00:00")]
    cur = [_alert("slot s1 wedged")]
    snapshot.stamp_first_seen(cur, prev, now="2026-09-19T00:00:00+00:00")
    assert cur[0]["first_seen"] == "2026-08-01T00:00:00+00:00"


def test_a_count_change_inside_the_text_keeps_the_date(no_history):
    prev = [dict(_alert("3 sessions blocked"), first_seen="2026-08-01T00:00:00+00:00")]
    cur = [_alert("7 sessions blocked")]
    snapshot.stamp_first_seen(cur, prev, now="2026-09-19T00:00:00+00:00")
    assert cur[0]["first_seen"] == "2026-08-01T00:00:00+00:00"


def test_a_vanished_then_returned_alert_gets_a_new_date(no_history):
    # It is absent from `prev` (as if a run in between never raised it) — this is
    # the accepted behaviour: an alert that comes back is treated as new, not as
    # having been open the whole time it was quiet.
    prev = [dict(_alert("other thing"), first_seen="2026-08-01T00:00:00+00:00")]
    cur = [_alert("slot s1 wedged")]
    snapshot.stamp_first_seen(cur, prev, now="2026-09-19T00:00:00+00:00")
    assert cur[0]["first_seen"] == "2026-09-19T00:00:00+00:00"


def test_a_corrupt_previous_snapshot_does_not_crash(no_history):
    no_history.write_text("{not json")
    assert snapshot.read_previous() is None
    cur = [_alert("slot s1 wedged")]
    snapshot.stamp_first_seen(cur, None, now="2026-09-19T00:00:00+00:00")
    assert cur[0]["first_seen"] == "2026-09-19T00:00:00+00:00"


def test_missing_previous_snapshot_reads_as_none():
    assert snapshot.read_previous(Path("/nonexistent/nope.json")) is None


def test_two_same_key_alerts_in_one_snapshot_get_an_ordinal_and_carry_separately(no_history):
    prev = [dict(_alert("slot s1 is stuck", severity="warn"), first_seen="2026-08-01T00:00:00+00:00"),
            dict(_alert("slot s2 is stuck", severity="warn"), first_seen="2026-09-10T00:00:00+00:00")]
    cur = [_alert("slot s1 is stuck", severity="warn"), _alert("slot s2 is stuck", severity="warn")]
    snapshot.stamp_first_seen(cur, prev, now="2026-09-19T00:00:00+00:00")
    assert [a["first_seen"] for a in cur] == ["2026-08-01T00:00:00+00:00", "2026-09-10T00:00:00+00:00"]


def test_build_adds_an_info_alert_when_there_is_no_previous_snapshot(planted, no_history):
    planted(PLANTED)
    snap = snapshot.build({"repos": []})
    info = [a for a in snap["alerts"] if a["source"] == "fleet"]
    assert len(info) == 1 and info[0]["severity"] == "info"
    assert "restarts today" in info[0]["text"]


def test_build_carries_first_seen_forward_across_two_runs(planted, no_history):
    planted(PLANTED)
    first = snapshot.build({"repos": []})
    no_history.write_text(json.dumps(first))
    second = snapshot.build({"repos": []})
    brain_first = next(a for a in first["alerts"] if a["source"] == "brain")
    brain_second = next(a for a in second["alerts"] if a["source"] == "brain")
    assert brain_first["first_seen"] == brain_second["first_seen"]
    assert not any(a["source"] == "fleet" for a in second["alerts"])
