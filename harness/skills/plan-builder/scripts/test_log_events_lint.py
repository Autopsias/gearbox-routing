"""Build warning for a declared log reader with no writer-reader roundtrip test."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_plan  # noqa: E402
from schema_check_harness import BASE, sess  # noqa: E402


def _warnings(tmp_path, capsys, **log_events):
    """Build the sample plan with log_events per session id; return the lines about them."""
    spec = copy.deepcopy(BASE)
    for sid, value in log_events.items():
        sess(spec, sid)["log_events"] = value
    build_plan.build(spec, tmp_path / "plan")
    out = capsys.readouterr()
    return [ln for ln in (out.out + out.err).splitlines()
            if "log_events" in ln or "roundtrip_test" in ln]


def test_reader_without_roundtrip_test_warns(tmp_path, capsys):
    lines = _warnings(tmp_path, capsys, s01={"writes": ["auto_halt"]}, s02={"reads": ["auto_halt"]})
    assert len(lines) == 1 and lines[0].startswith("WARNING:")
    assert "s02" in lines[0] and "auto_halt" in lines[0] and "s01" not in lines[0]


def test_reader_with_roundtrip_test_is_quiet(tmp_path, capsys):
    assert _warnings(tmp_path, capsys, s01={"writes": ["auto_halt"]},
                     s02={"reads": ["auto_halt"], "roundtrip_test": "scripts/test_x.py"}) == []


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_roundtrip_test_does_not_suppress_warning(tmp_path, capsys, blank):
    lines = _warnings(tmp_path, capsys, s01={"writes": ["auto_halt"]},
                      s02={"reads": ["auto_halt"], "roundtrip_test": blank})
    assert len(lines) == 1 and "s02" in lines[0] and "auto_halt" in lines[0]


def test_build_without_log_events_matches_baseline(tmp_path, capsys):
    # The full before/after bundle compare is session evidence; this pins the silence.
    assert _warnings(tmp_path, capsys) == []


def test_read_event_nobody_writes_warns(tmp_path, capsys):
    lines = _warnings(tmp_path, capsys, s01={"writes": ["auto_hlt"]}, s02={"reads": ["auto_halt"]})
    assert len(lines) == 1 and lines[0].startswith("WARNING:")
    assert "s02" in lines[0] and "auto_halt" in lines[0]


@pytest.mark.parametrize("wrong", [
    ["auto_halt"],
    {"roundtrip_test": 3},
    {"reads": "auto_halt"},
    {"writes": [1]},
    {"read": ["auto_halt"]},
])
def test_wrong_type_is_refused(tmp_path, capsys, wrong):
    with pytest.raises(ValueError, match="log_events"):
        _warnings(tmp_path, capsys, s02=wrong)
