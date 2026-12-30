"""explain.py: every known situation gets a briefing keyed on STRUCTURED state, the
recommendation follows the checked fact, and an unknown situation gets None."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import explain  # noqa: E402
from alert_key import alert_key, alert_key_filename  # noqa: E402

PATHS = {"harbor": "/src/harbor"}


def plan(name, **kw):
    return {"repo": "harbor", "plan": name, "title": name.title(), "next_action": "land",
            "blocked_sessions": [], "sessions_by_status": {"DONE": ["s01"]},
            "run_state_age_days": 12.0, "land": None, **kw}


def alert(name, text="LAND PARKED — whatever the tool says"):
    return {"source": "plans", "severity": "act", "repo": "harbor", "plan": name, "text": text,
            "fix_command": "run.py status"}


def parked(kind, **facts):
    return plan("p1", land={"state": "parked", "park_kind": kind}, **facts)


@pytest.mark.parametrize("kind", sorted(explain.PARKS))
def test_every_park_kind_has_a_full_briefing(kind):
    b = explain.brief([alert("p1")], {("harbor", "p1"): parked(kind, commits_not_on_default=0)}, PATHS)
    assert set(b) == {"kind", "on_main", "name", "happened", "checked", "options", "recommend",
                      "prompt"}
    assert b["kind"] == "land" and b["on_main"] is True     # the card's "Close plan" keys on this
    assert 1 <= len(b["options"]) <= 3 and "/src/harbor" in b["prompt"] and "p1" in b["prompt"]
    assert b["recommend"].startswith("Close the plan") and "Do not merge or push" in b["prompt"]


def test_work_missing_from_main_never_recommends_closing():
    p = parked("default-unresolved", commits_not_on_default=4)
    b = explain.brief([alert("p1")], {("harbor", "p1"): p}, PATHS)
    assert "NOT yet on the main branch" in b["checked"] and "4 commits" in b["checked"]
    assert b["recommend"].startswith("Finish the merge") and b["options"][0][0] == "Finish the merge by hand"
    assert "before I approve" in b["prompt"]


def test_unknown_fact_says_so_and_asks_for_a_check_first():
    p = parked("default-unresolved", commits_not_on_default=None, commits_naming_plan_on_default=14)
    b = explain.brief([alert("p1")], {("harbor", "p1"): p}, PATHS)
    assert "14 commits that name the plan" in b["checked"] and "could not compare" in b["checked"]
    assert b["recommend"].startswith("Have Claude check first")
    p = parked("default-unresolved")                       # nothing known at all
    assert "could not check" in explain.brief([alert("p1")], {("harbor", "p1"): p}, PATHS)["checked"]


def test_blocked_group_splits_by_age_and_advises_each_part():
    text = "%s: investigate blocked work (a BLOCKED session, an orphaned DOING session or unmet dependencies)"
    plans = {("harbor", n): plan(n, next_action="blocked", run_state_age_days=age)
             for n, age in (("old", 100.0), ("fresh", 0.1))}
    rows = [alert(n, text % n) for n in ("old", "fresh")]
    split = explain.parts(rows, plans)
    assert sorted(len(p) for p in split) == [1, 1]
    picks = {p[0]["plan"]: explain.brief(p, plans, PATHS)["recommend"] for p in split}
    assert picks["old"].startswith("Probably close it") and picks["fresh"].startswith("Probably nothing")
    assert explain.parts([alert("p1")], plans) == [[alert("p1")]]      # other groups stay whole


RUNNING = {"next_action": "blocked", "lifecycle": "active", "blocked_sessions": ["s01"], "run_state_age_days": 0.0,
           "sessions_by_status": {"BLOCKED": ["s01"], "DOING": ["s02"]}}


def blocked_words(**facts):
    p = plan("p1", **{**RUNNING, **facts})
    b = explain.brief([alert("p1", "p1: investigate blocked work (a BLOCKED session)")], {("harbor", "p1"): p}, PATHS)
    return b["name"], b["happened"]


@pytest.mark.planted("scripts/fleet/explain.py", "at_work = all(_at_work(p) for p in plans)", "at_work = False")
def test_a_plan_with_one_blocked_part_and_one_at_work_did_not_stop():
    """The page said "nothing retries it" while an agent ran the next part."""
    assert blocked_words() == ("One part of a plan is blocked", explain.PART_BLOCKED)


@pytest.mark.planted("scripts/fleet/explain.py", "at_work = all(_at_work(p) for p in plans)", "at_work = True")
@pytest.mark.parametrize("facts", [
    {"sessions_by_status": {"BLOCKED": ["s01"], "TODO": ["s02"]}}, {"run_state_age_days": 0.5}, {"run_state_age_days": None},
    {"lifecycle": "stale-lock"}, {"blocked_sessions": [], "sessions_by_status": {"DOING": ["s02"]}}])
def test_a_plan_that_stopped_still_says_so(facts):
    assert blocked_words(**facts) == ("Plan stopped on a blocked session", explain.BLOCKED_HAPPENED)


def test_unknown_situation_and_unknown_plan_return_none():
    assert explain.brief([alert("p1")], {("harbor", "p1"): plan("p1")}, PATHS) is None
    assert explain.brief([alert("ghost")], {}, PATHS) is None
    odd = parked("a-park-kind-nobody-wrote-up")
    assert explain.brief([alert("p1")], {("harbor", "p1"): odd}, PATHS) is None


# --- read_diagnosis ---------------------------------------------------------

DIAGNOSED_AT = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)


def diag_alert(name="p1", first_seen="2026-09-15T00:00:00+00:00", text="LAND PARKED — x"):
    a = alert(name, text)
    a["first_seen"] = first_seen
    return a


def write_record(tmp_path, a, *, diagnosed_at=DIAGNOSED_AT, key=None, model="sonnet",
                 likely_cause="the default branch was renamed", evidence=("git log",),
                 proposed_fix=("git branch -m main trunk",), stored_first_seen=None):
    record = {
        "schema_version": 1,
        "alert_key": key if key is not None else alert_key(a),
        "diagnosed_at": diagnosed_at.isoformat(),
        "alert": dict(a, first_seen=stored_first_seen if stored_first_seen is not None
                      else a.get("first_seen")),
        "repo": a.get("repo"), "plan": a.get("plan"), "model": model,
        "diagnosis": {"likely_cause": likely_cause, "evidence": list(evidence),
                      "proposed_fix": list(proposed_fix), "changed_nothing": True},
    }
    path = tmp_path / alert_key_filename(alert_key(a))
    path.write_text(json.dumps(record), encoding="utf-8")
    return record


def test_read_diagnosis_returns_the_stored_proposal(tmp_path):
    a = diag_alert()
    write_record(tmp_path, a, likely_cause="a <script>hostile</script> cause",
                 evidence=["manifest.json: next_action"],
                 proposed_fix=["fleet ahoy", "echo <script>x</script>"])
    d = explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW)
    assert d["likely_cause"] == "a <script>hostile</script> cause"
    assert d["evidence"] == ["manifest.json: next_action"]
    assert d["proposed_fix"] == ["fleet ahoy", "echo <script>x</script>"]
    assert d["model"] == "sonnet" and d["age_days"] == 3 and d["folded"] is False


def test_read_diagnosis_ignores_a_stored_key_that_does_not_match(tmp_path):
    """alert_key_filename() truncates a sha256 to 16 hex chars — a filename
    collision is possible, and the diagnosis inside must never be trusted for
    an alert it was not written for."""
    a = diag_alert()
    write_record(tmp_path, a, key="some other alert's key entirely")
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is None


def test_a_sibling_alert_never_gets_its_neighbours_diagnosis(tmp_path):
    """alert_key() ignores digits on purpose, so "slot s1 is stuck" and "slot s2
    is stuck" share one key AND one filename. Before 2026-09-21 slot s2's row
    rendered slot s1's diagnosis, naming s1's own lock file: the stored key
    matched, so the key check could not catch it. The stored alert's RAW text is
    what tells the two siblings apart."""
    s1 = diag_alert(text="slot s1 is stuck")
    s2 = diag_alert(text="slot s2 is stuck")
    assert alert_key(s1) == alert_key(s2), "the shared key is this test's premise"
    assert alert_key_filename(alert_key(s1)) == alert_key_filename(alert_key(s2))
    write_record(tmp_path, s1, likely_cause="slot s1's own lock file is stale")
    # The CONTROL: the alert the record WAS written for must still read it, or this
    # test would pass just as well against a reader that returns None for everything.
    owner = explain.read_diagnosis(s1, diagnoses_dir=tmp_path, now=NOW)
    assert owner["likely_cause"] == "slot s1's own lock file is stale"
    assert explain.read_diagnosis(s2, diagnoses_dir=tmp_path, now=NOW) is None


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("diagnosis"),
    lambda r: r["diagnosis"].update(likely_cause=""),
    lambda r: r["diagnosis"].update(evidence=[]),
    lambda r: r["diagnosis"].update(proposed_fix="not-a-list"),
    lambda r: r.pop("diagnosed_at"),
])
def test_read_diagnosis_ignores_a_malformed_record(tmp_path, mutate):
    a = diag_alert()
    key = alert_key(a)
    record = {"alert_key": key, "diagnosed_at": DIAGNOSED_AT.isoformat(),
              "alert": a, "model": "sonnet",
              "diagnosis": {"likely_cause": "x", "evidence": ["e"],
                           "proposed_fix": ["f"], "changed_nothing": True}}
    mutate(record)
    (tmp_path / alert_key_filename(key)).write_text(json.dumps(record), encoding="utf-8")
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is None


def test_read_diagnosis_is_none_for_no_file_and_for_unreadable_json(tmp_path):
    a = diag_alert()
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is None
    (tmp_path / alert_key_filename(alert_key(a))).write_text("not json", encoding="utf-8")
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is None


def test_read_diagnosis_folds_an_earlier_occurrence(tmp_path):
    """The diagnosis was written when this alert first_seen was 09-01. The alert
    then cleared and reappeared with a NEW, later first_seen — the diagnosis is
    for a problem that already went away."""
    a = diag_alert(first_seen="2026-09-18T00:00:00+00:00")
    write_record(tmp_path, a, stored_first_seen="2026-09-01T00:00:00+00:00")
    d = explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW)
    assert d["folded"] is True


def test_read_diagnosis_does_not_fold_the_same_occurrence(tmp_path):
    a = diag_alert(first_seen="2026-09-15T00:00:00+00:00")
    write_record(tmp_path, a, stored_first_seen="2026-09-15T00:00:00+00:00")
    d = explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW)
    assert d["folded"] is False


@pytest.mark.parametrize("stored", [[], "x", 1, ["LAND PARKED — x"], None, {}])
def test_a_malformed_stored_alert_reads_as_no_diagnosis(tmp_path, stored):
    """fid 644f2f2387: a truthy non-object `alert` (`"x"`, `1`, a list) reached
    `.get` and raised AttributeError, breaking the page. `[]`, null and `{}` hold
    no text, so they never match this alert's text either."""
    a = diag_alert()
    record = write_record(tmp_path, a)
    record["alert"] = stored
    (tmp_path / alert_key_filename(alert_key(a))).write_text(json.dumps(record), encoding="utf-8")
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is None


def test_an_empty_alert_text_is_a_present_text(tmp_path):
    a = diag_alert(text="")
    write_record(tmp_path, a)
    assert explain.read_diagnosis(a, diagnoses_dir=tmp_path, now=NOW) is not None
