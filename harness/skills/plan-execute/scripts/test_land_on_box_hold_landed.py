#!/usr/bin/env python3
"""A landed plan with a historical on_box_hold must not halt run.py plan."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auto_dispatch as ad  # noqa: E402
import auto_triage as at  # noqa: E402
import land_state as lst  # noqa: E402


def test_scan_land_on_box_hold_skips_landed_state(tmp_path, monkeypatch):
    monkeypatch.setattr(lst, "context", lambda _p: {"plan": "demo"})
    monkeypatch.setattr(lst, "load", lambda _p, _c: {"state": "landed", "on_box_hold": ["llm-review-high"]})
    assert ad._scan_land_on_box_hold(tmp_path) is None
    assert at._active_land_on_box_hold(tmp_path) == []


def test_scan_land_on_box_hold_still_halts_active_land(tmp_path, monkeypatch):
    monkeypatch.setattr(lst, "context", lambda _p: {"plan": "demo"})
    monkeypatch.setattr(lst, "load", lambda _p, _c: {"state": "pr-ready", "on_box_hold": ["llm-review-high"]})
    stop = ad._scan_land_on_box_hold(tmp_path)
    assert stop is not None and stop["kind"] == "on_box_hold"
    assert at._active_land_on_box_hold(tmp_path) == ["llm-review-high"]
