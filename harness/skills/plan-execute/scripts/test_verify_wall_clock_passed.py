"""Regression tests: already-passed sessions do not halt on active wall-clock expiry."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import auto_policy as ap  # noqa: E402
import auto_rework as arw  # noqa: E402
import verify as vfy  # noqa: E402
from test_auto_rework import _review_plan  # noqa: E402


def test_verify_finalize_succeeds_after_wall_clock_cap_when_all_gates_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once all gates are passed, verify_finalize must not halt on active wall-clock expiry."""
    plan_dir = _review_plan(tmp_path / "passed_wc", max_rework=1)
    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01"])

    beg = vfy.verify_begin(plan_dir, "s01")
    assert beg["action"] == "invoke-skill"

    # Gate passes well within the 45-minute session cap.
    monkeypatch.setattr(time, "time", lambda: t0 + 30.0)
    rec = vfy.verify_record(plan_dir, "s01", "gate:rev", "done")
    assert rec["action"] == "passed"

    # Active clock exceeds the 45m session cap (and 180m plan cap) before finalize runs.
    monkeypatch.setattr(time, "time", lambda: t0 + 4 * 3600.0)
    assert ap.clock_elapsed(plan_dir, "s01")["session_active_elapsed_s"] > 45 * 60

    fin = vfy.verify_finalize(plan_dir, "s01")
    assert fin["action"] == "done"

    # Re-entering _advance on an already-passed session also stays passed instead of halting.
    re_rec = vfy.verify_record(plan_dir, "s01", "gate:rev", "done")
    assert re_rec["action"] == "passed"
