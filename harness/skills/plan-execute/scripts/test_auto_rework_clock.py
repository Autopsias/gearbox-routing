"""Session clock is a notice under --auto, split out of test_auto_rework.py to stay under the file-size bound."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path
import time

import auto_policy as ap
import auto_rework as arw
import run_state_io as rsi
from test_auto_rework import _decision_files
from test_verify import make_plan


def test_session_clock_is_a_notice_once_per_crossing_and_non_auto_is_untouched(tmp_path: Path) -> None:
    plan = tmp_path / "clk_notice"
    plan.mkdir()
    sess = {"id": "s01", "title": "Slow", "items": ["it-1"], "model": "Sonnet", "prompt": "do it"}
    plan_dir = make_plan(plan, [sess], gates={})
    now = time.time()
    ap.clock_start(plan_dir, "s01", now=now - 46 * 60)  # 2760s > 2700s session threshold

    # Non-auto: no decision file, no event, no halt.
    assert arw.check_wall_clock_expiry(plan_dir, "s01") is None
    assert not _decision_files(plan_dir, "s01")

    ap.set_auto_mode(plan_dir, True)
    before = ap.get_auto_action_counts(plan_dir, "s01")
    assert arw.check_wall_clock_expiry(plan_dir, "s01") is None  # continues, no halt
    assert arw.check_wall_clock_expiry(plan_dir, "s01") is None  # second crossing check: no duplicate
    assert not rsi.is_halted(plan_dir)
    assert ap.get_auto_action_counts(plan_dir, "s01") == before  # no action budget charged
    notices = [f for f in _decision_files(plan_dir, "s01") if "session_clock_notice" in f.read_text()]
    assert len(notices) == 1
    events = [json.loads(line) for line in (plan_dir / "run.ndjson").read_text().splitlines()]
    assert sum(e["event"] == "session_clock_notice" for e in events) == 1

    # A raised threshold that is crossed later is a new crossing.
    ap.clock_start(plan_dir, "s01", now=now - 46 * 60)
    cfg = arw.build_breaker_config(plan_dir, Namespace(auto_session_budget_min=40.0))
    assert arw.note_session_clock(plan_dir, "s01", ap.clock_elapsed(plan_dir, "s01"), cfg) is True
