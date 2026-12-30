"""Tests for scripts/improve_ledger.py (the /improve evidence-ledger writer)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import improve_ledger as il  # noqa: E402


def _ledger(tmp_path, data):
    p = tmp_path / "ledger.json"
    p.write_text(json.dumps(data))
    return p


def test_appends_to_existing_gap_by_key(tmp_path):
    p = _ledger(tmp_path, {"gaps": [{"key": "k", "sightings": [{"session": "a", "quote": "q", "seen": "2026-12-01"}], "retired": None}], "rejections": []})
    assert il.add_sighting(p, "k", "b", "q2", "2026-12-12") == 2
    gaps = json.loads(p.read_text())["gaps"]
    assert isinstance(gaps, list) and len(gaps) == 1
    assert gaps[0]["sightings"][-1] == {"session": "b", "quote": "q2", "seen": "2026-12-12"}


def test_new_gap_is_a_list_entry(tmp_path):
    p = _ledger(tmp_path, {"gaps": [], "rejections": []})
    assert il.add_sighting(p, "new", "s", "q", "2026-12-12") == 1
    assert json.loads(p.read_text())["gaps"][0]["key"] == "new"


def test_same_sighting_twice_is_not_duplicated(tmp_path):
    p = _ledger(tmp_path, {"gaps": [], "rejections": []})
    il.add_sighting(p, "k", "s", "q", "2026-12-12")
    il.add_sighting(p, "k", "s", "q", "2026-12-12")
    assert len(json.loads(p.read_text())["gaps"][0]["sightings"]) == 1


def test_new_quote_from_same_session_keeps_first_quote_and_date(tmp_path):
    p = tmp_path / "ledger.json"
    assert il.add_sighting(p, "gap", "one", "first", "2026-09-12") == 1
    assert il.add_sighting(p, "gap", "one", "second", "2026-12-12") == 0  # No renewal past 90 days.
    assert il.add_sighting(p, "gap", "two", "other", "2026-12-12") == 1
    assert json.loads(p.read_text())["gaps"][0]["sightings"] == [
        {"session": "one", "quote": "first", "seen": "2026-09-12"},
        {"session": "two", "quote": "other", "seen": "2026-12-12"},
    ]


def test_malformed_sighting_does_not_hide_first_valid_quote(tmp_path):
    bad = {"session": "one", "quote": "invalid date", "seen": "2026-02-29"}
    p = _ledger(tmp_path, {"gaps": [{"key": "gap", "sightings": [bad]}], "rejections": []})
    assert il.add_sighting(p, "gap", "one", "first", "2026-12-12") == 1
    assert il.add_sighting(p, "gap", "one", "second", "2026-12-13") == 1
    assert json.loads(p.read_text())["gaps"][0]["sightings"] == [
        bad, {"session": "one", "quote": "first", "seen": "2026-12-12"},
    ]


def test_refuses_object_shaped_gaps(tmp_path):
    p = _ledger(tmp_path, {"gaps": {"k": {}}, "rejections": []})
    before = p.read_text()
    with pytest.raises(SystemExit):
        il.add_sighting(p, "k", "s", "q", "2026-12-12")
    assert p.read_text() == before


def test_cli_prints_session_count(tmp_path, capsys):
    p = _ledger(tmp_path, {"gaps": [], "rejections": []})
    assert il.main(["add-sighting", "--key", "k", "--session", "s", "--quote", "q", "--ledger", str(p)]) == 0
    assert "k: 1 distinct session(s)" in capsys.readouterr().out


def test_legacy_dates_normalized_without_losing_evidence(tmp_path):
    rows = [
        {"session": "expired", "quote": "old", "date": "2026-09-12"},
        {"session": "boundary", "quote": "keep", "date": "2026-09-13"},
        {"session": "both", "quote": "q", "seen": "2026-12-01", "date": "2026-08-01"},
        {"session": "bad", "quote": "q", "date": "invalid"},
    ]
    data = {"gaps": [{"key": "k", "sightings": rows}, {"key": "other", "sightings": rows[:1]}],
            "rejections": [{"edit": "unchanged"}]}
    path = _ledger(tmp_path, data)
    assert il.add_sighting(path, "k", "new", "q", "2026-12-12") == 3
    for row in rows[:2]:
        row["seen"] = row.pop("date")
    rows.append({"session": "new", "quote": "q", "seen": "2026-12-12"})
    assert json.loads(path.read_text()) == data
    assert il.add_sighting(path, "k", "new", "q", "2026-12-12") == 3
    assert json.loads(path.read_text()) == data


def test_invalid_date_does_not_change_ledger(tmp_path):
    path = _ledger(tmp_path, {"gaps": [], "rejections": []})
    before = path.read_bytes()
    with pytest.raises(SystemExit, match="YYYY-MM-DD"):
        il.add_sighting(path, "k", "s", "q", "2026-02-29")
    assert path.read_bytes() == before


def test_retire_cli_sets_iso_date_layer_and_normalizes_legacy_dict_retired(tmp_path, capsys):
    path = _ledger(tmp_path, {
        "gaps": [
            {"key": "old-dict", "sightings": [], "retired": {"date": "2026-12-18", "by": "PR #1"}},
            {"key": "target", "sightings": [{"session": "s1", "quote": "q", "seen": "2026-12-19"}], "retired": None},
        ],
        "rejections": [],
    })
    assert il.main([
        "retire", "--key", "target", "--layer", "shape", "--retired", "2026-12-20",
        "--built", "pr-728", "--ledger", str(path),
    ]) == 0
    assert "target: retired 2026-12-20 (shape)" in capsys.readouterr().out
    gaps = {g["key"]: g for g in json.loads(path.read_text())["gaps"]}
    assert gaps["target"]["retired"] == "2026-12-20"
    assert gaps["target"]["layer"] == "shape"
    assert gaps["target"]["built"] == "pr-728"
    assert gaps["old-dict"]["retired"] == "2026-12-18"


def test_retire_rejects_bad_date_or_layer_without_changing_ledger(tmp_path):
    path = _ledger(tmp_path, {"gaps": [], "rejections": []})
    before = path.read_bytes()
    with pytest.raises(SystemExit, match="YYYY-MM-DD"):
        il.retire_gap(path, "k", "shape", "2026-02-29")
    with pytest.raises(SystemExit, match="layer"):
        il.retire_gap(path, "k", "bogus", "2026-12-20")
    assert path.read_bytes() == before
