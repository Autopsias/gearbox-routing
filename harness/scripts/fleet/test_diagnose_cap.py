"""The cap: read at run time, counted over the local calendar day, taken under a
lock — invariant I2 of s07, and nothing else.

Split out of test_diagnose.py along the invariant seam. That file was
at the 800-line test bound when a malformed-plan-row test and an undecodable-git-
output test had to land, and I2 is the group that stands on its own. The tests MOVED
as they were: none was rewritten, and the fake runner, the `box` sandbox and the
alert/ledger planters come from diagnose_fakes.py, which both halves stand on — the
seam fleet_fakes.py already set when test_collect_api_spend.py hit the same bound.
"""

import sys
from datetime import timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import diagnose as dg  # noqa: E402
import diagnose_ledger as dl  # noqa: E402
# `box` is loaded as a plugin, never imported: every test here takes it as an
# argument, so importing the name would shadow the fixture (ruff F811).
pytest_plugins = ["diagnose_fakes"]

from diagnose_fakes import (NOW, FakeRunner, act_alert, good_stdout,  # noqa: E402
                           stamp_at, started_row)


# ==========================================================================
# I2 — the cap: read at run time, counted over the local day, taken under a lock
# ==========================================================================
def test_the_cap_comes_from_the_adrs_owner_decision(box):
    assert dl.read_cap(box.repo_root) == 3


def test_a_missing_adr_file_means_no_cap(tmp_path):
    assert dl.read_cap(tmp_path / "empty-tree") is None


def test_a_missing_owner_section_means_no_cap(box):
    (box.repo_root / dl.ADR_RELPATH).write_text("# 0003\n\ncap: 3\n", encoding="utf-8")
    assert dl.read_cap(box.repo_root) is None


@pytest.mark.parametrize("planted",
                          ["cap: TBD", "cap: three", "cap: 2.5", "cap: -1", "(no cap line)"])
def test_a_non_integer_cap_means_no_cap(box, planted):
    (box.repo_root / dl.ADR_RELPATH).write_text(
        "# 0003\n\n## Owner decision\n\n%s\n" % planted, encoding="utf-8")
    assert dl.read_cap(box.repo_root) is None


def test_a_cap_in_a_later_section_is_not_read(box):
    (box.repo_root / dl.ADR_RELPATH).write_text(
        "# 0003\n\n## Owner decision\n\nstill to decide\n\n## Appendix\n\ncap: 99\n",
        encoding="utf-8")
    assert dl.read_cap(box.repo_root) is None


def test_no_usable_cap_runs_nothing_and_writes_no_ledger_row(box):
    (box.repo_root / dl.ADR_RELPATH).write_text("# 0003\n", encoding="utf-8")
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner)
    assert code == 0
    assert runner.calls == []
    assert not box.ledger.exists()
    assert "no usable `cap: N`" in printed


def test_started_rows_count_toward_the_cap_even_when_the_run_failed():
    rows = [started_row(NOW), {"ts": NOW.isoformat(), "event": "error", "error": "timeout"}]
    assert dl.started_today(rows, now=NOW) == 1   # the error row is not a second slot


def test_started_today_uses_the_local_calendar_day():
    local_now = NOW.astimezone()
    if local_now.utcoffset() == timedelta(0):
        pytest.skip("this machine runs on UTC, so a local date can never differ from a UTC one")
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    inside = local_midnight + timedelta(minutes=30)
    outside = local_midnight - timedelta(minutes=30)
    # Both instants share ONE UTC date, so counting by UTC date would answer 2.
    assert inside.astimezone(timezone.utc).date() == outside.astimezone(timezone.utc).date()
    assert dl.started_today([started_row(inside), started_row(outside)], now=inside) == 1


def test_the_cap_stops_the_run_once_it_is_used_up(box):
    for _ in range(3):
        dl.append_ledger(started_row(NOW), box.ledger)
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner)
    assert code == 0
    assert runner.calls == []
    assert "cap 3 reached" in printed


def test_a_started_row_is_written_before_the_headless_call(box):
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    runner = FakeRunner(good_stdout())
    rows_at_call = []

    def watching(argv, **kwargs):
        rows_at_call.extend(box.rows())
        return runner(argv, **kwargs)

    box.run(watching)
    assert [r["event"] for r in rows_at_call] == ["started"]
    assert [r["event"] for r in box.rows()] == ["started", "ok"]


def _local_midnight_around(when):
    return when.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)


def test_each_reservation_takes_its_own_time_across_local_midnight(box):
    """The daily cap must roll at local midnight DURING a run, not at its start.

    Two of the pre-midnight day's three slots are already used, so that day has
    exactly one left. The first diagnosis takes it; the second starts two minutes
    after midnight and belongs to a fresh day, so it must run too.
    """
    midnight = _local_midnight_around(NOW)
    before, after = midnight - timedelta(minutes=2), midnight + timedelta(minutes=2)
    for _ in range(2):
        dl.append_ledger(started_row(before - timedelta(hours=1)), box.ledger)
    # Stamped at this test's OWN clock. The default stamp is NOW, and both midnight
    # tests run before NOW, so the snapshot would read as dated in the future — which
    # the freshness gate refuses, for a reason that is not this test's subject.
    box.plant_snapshot([act_alert("a", "2026-06-01T00:00:00+00:00"),
                        act_alert("b", "2026-07-01T00:00:00+00:00")],
                       generated_at=stamp_at(before))
    ticks = iter([before, after])
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner, now=before, clock=lambda: next(ticks))
    assert code == 0
    assert len(runner.calls) == 2, printed
    stamped = [dl.parse_ts(r["ts"]).astimezone().date()
               for r in box.rows() if r["event"] == "started" and r.get("plan")]
    assert stamped[0] != stamped[1]      # each row carries the day it really started in


def test_one_timestamp_for_the_whole_command_would_lose_the_second_slot(box):
    """The known positive for the test above: freeze the clock — which is what
    capturing `now` once per command did — and the post-midnight diagnosis is
    wrongly counted against the used-up day before it."""
    midnight = _local_midnight_around(NOW)
    before = midnight - timedelta(minutes=2)
    for _ in range(2):
        dl.append_ledger(started_row(before - timedelta(hours=1)), box.ledger)
    # Stamped at this test's OWN clock. The default stamp is NOW, and both midnight
    # tests run before NOW, so the snapshot would read as dated in the future — which
    # the freshness gate refuses, for a reason that is not this test's subject.
    box.plant_snapshot([act_alert("a", "2026-06-01T00:00:00+00:00"),
                        act_alert("b", "2026-07-01T00:00:00+00:00")],
                       generated_at=stamp_at(before))
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner, now=before, clock=lambda: before)
    assert code == 0
    assert len(runner.calls) == 1
    assert "cap 3 reached" in printed


def test_an_alert_an_unfinished_started_row_already_holds_is_skipped(box):
    """Two runs must not reserve the same alert. The first run's `started` row is
    the reservation, and it is still young enough to be in flight."""
    held = act_alert("p1", "2026-06-01T00:00:00+00:00")
    free = act_alert("p2", "2026-07-01T00:00:00+00:00")
    dl.append_ledger(started_row(NOW - timedelta(minutes=1), key=dg.alert_key(held)), box.ledger)
    box.plant_snapshot([held, free])
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner)
    assert code == 0
    assert len(runner.calls) == 1
    assert "already holds this alert" in printed
    assert [r.get("plan") for r in box.rows() if r["event"] == "started" and r.get("plan")] == ["p2"]


def test_an_abandoned_started_row_stops_holding_the_alert(box):
    """The reservation must not be permanent: a run that died without an outcome
    leaves a `started` row, and past ABANDON_AFTER_S the alert is free again (the
    left_behind collector is what reports the abort)."""
    alert = act_alert("p1", "2026-06-01T00:00:00+00:00")
    dead = NOW - timedelta(seconds=dl.ABANDON_AFTER_S + 60)
    dl.append_ledger(started_row(dead, key=dg.alert_key(alert)), box.ledger)
    box.plant_snapshot([alert])
    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner)
    assert code == 0
    assert len(runner.calls) == 1, printed


def test_the_reservation_re_checks_the_rediagnosis_window_under_the_lock(box):
    """Another run can finish this alert between this run's screen and its
    reservation. The clock callable is the seam: _reserve() calls it first, so
    writing the diagnosis there plants the race exactly where it happens."""
    alert = act_alert("p1", "2026-06-01T00:00:00+00:00")
    box.plant_snapshot([alert])
    picked, _ = dg.eligible_alerts({"alerts": [alert]}, now=NOW, diagnoses_dir=box.diagnoses)
    assert [a["plan"] for a in picked] == ["p1"]      # eligible when the run started

    def a_second_run_finishes_it():
        dl.write_diagnosis({"alert_key": dg.alert_key(alert), "diagnosed_at": NOW.isoformat(),
                            "diagnosis": {}}, box.diagnoses)
        return NOW

    runner = FakeRunner(good_stdout())
    code, printed = box.run(runner, clock=a_second_run_finishes_it)
    assert code == 0
    assert runner.calls == []
    assert "under %d days ago" % dl.REDIAGNOSE_AFTER_DAYS in printed
    assert not box.ledger.exists()                   # no slot burnt on a done alert


def test_a_second_instance_that_cannot_take_the_lock_exits_0_and_says_so(box):
    box.plant_snapshot([act_alert("p1", "2026-09-01T00:00:00+00:00")])
    runner = FakeRunner(good_stdout())
    with dl.Lock() as held:
        assert held is not None
        code, printed = box.run(runner)
    assert code == 0
    assert runner.calls == []
    assert "another run holds" in printed
    assert not box.ledger.exists()
