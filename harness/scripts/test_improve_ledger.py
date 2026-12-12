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
