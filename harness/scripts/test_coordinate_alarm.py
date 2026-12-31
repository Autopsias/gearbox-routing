"""The alarm of the coordinator names what slows the work, once, and stays quiet when all is well."""
import os
import subprocess

import coordinate_alarm as alarm
import pytest

NOW = 1_000_000.0
FINE = {"power": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t83%; charging;", "free_gb": 80.0, "listed": []}


def job(pid=7, **more):
    return {"pid": pid, "program": "python", "session_id": "s-1", **more}


def test_a_healthy_mac_is_silent():
    young = [(job(state="queued", deadline=None), NOW - 60), (job(8, state="running", deadline=NOW + 1800, max_run=2700), NOW - 60),
             (job(9, state="running", deadline=NOW + 460, max_run=1200), NOW - 740)]
    assert alarm.alarms(NOW, {}, **{**FINE, "listed": young}) == {}


def test_each_slow_thing_is_named():
    power = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t72%; discharging; 1:31 remaining"
    listed = [(job(state="queued", deadline=None), NOW - 1500), (job(8, state="running", deadline=NOW + 240, max_run=2700, session_id=None, branch="plan/p3"), NOW - 3000)]
    found = alarm.alarms(NOW, {"s-1": "Benchmark"}, power=power, free_gb=33.0, listed=listed)
    assert sorted(found) == ["battery", "disk", "limit-8", "queued-7"]
    assert "72%" in found["battery"] and "33 GB" in found["disk"]
    assert "Benchmark waits 25 minutes" in found["queued-7"] and "of branch plan/p3 in 4 minutes (pid 8)" in found["limit-8"]


def test_an_alarm_is_told_once_an_hour_and_again_when_it_comes_back(tmp_path):
    told, found = tmp_path / "told", {"disk": "only 33 GB"}
    assert alarm.news(found, NOW, told) == found
    os.utime(told / "disk", (NOW, NOW))
    assert alarm.news(found, NOW + 60, told) == {}
    assert alarm.news(found, NOW + 3700, told) == found
    assert alarm.news({}, NOW + 3800, told) == {}
    assert alarm.news(found, NOW + 3900, told) == found


def test_a_damaged_job_file_is_skipped(tmp_path):
    (tmp_path / "1.json").write_bytes(b"\xff{")
    (tmp_path / "2.json").write_text("[]")
    (tmp_path / "3.json").write_text('{"pid": %d, "state": "queued"}' % os.getpid())
    assert [j["pid"] for j, _ in alarm.jobs(tmp_path)] == [os.getpid()]


def test_a_job_that_ended_is_skipped(tmp_path):
    ended = subprocess.Popen(["true"])
    ended.wait()
    (tmp_path / "1.json").write_text('{"pid": %d, "state": "running"}' % ended.pid)
    assert alarm.jobs(tmp_path) == []


def test_the_processor_time_goes_to_the_tab_that_started_the_program():
    before = alarm.processes("10 1 0:01.00 1000000 claude --x\n11 10 0:05.00 500000 python -m pytest\n20 1 1:00.00 200000 /Applications/Orca Helper --y\n")
    after = alarm.processes("10 1 0:01.00 1000000 claude --x\n11 10 0:25.00 500000 python -m pytest\n20 1 1:05.00 200000 /Applications/Orca Helper --y\n12 11 0:02.00 1000 git\n")
    assert alarm.shares(before, after, {"10": "Benchmark"}, 10) == [(2.2, 1.501, "Benchmark"), (0.5, 0.2, "(no tab) Orca Helper")]


@pytest.mark.parametrize("status, warns", [("Discharging", True), ("Charging", False), ("Full", False)])
def test_a_battery_on_linux_gives_the_same_alarm(tmp_path, status, warns):
    (tmp_path / "AC").mkdir()
    (tmp_path / "BAT0").mkdir()
    (tmp_path / "BAT0" / "status").write_text(status + "\n", encoding="utf-8")
    (tmp_path / "BAT0" / "capacity").write_text("72\n", encoding="utf-8")
    found = alarm.alarms(NOW, {}, power=alarm.linux_power(tmp_path), free_gb=80.0, listed=[])
    assert ("72%" in found.get("battery", "")) is warns
