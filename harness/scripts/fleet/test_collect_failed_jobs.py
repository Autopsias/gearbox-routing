"""A scheduled job that fails must reach the fleet page, and a healthy or foreign one must not."""
import json
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_alerts  # noqa: E402
import collect_failed_jobs as cfj  # noqa: E402

HEAD = "PID\tStatus\tLabel\n"
RULE = {"failed_jobs": {"prefixes": ["com.gearbox.", "com.example."], "ignore": {"com.gearbox.auto-update": "why"}}}


def _launchctl(monkeypatch, text):
    monkeypatch.setattr(cfj, "_run_checked", lambda cmd: SimpleNamespace(out=text))


def test_a_failed_job_gives_one_alert_with_its_log(tmp_path, monkeypatch):
    monkeypatch.setattr(cfj, "AGENTS", tmp_path)
    (tmp_path / "com.example.calendar.plist").write_bytes(plistlib.dumps({"StandardErrorPath": "/x/err.log"}))
    _launchctl(monkeypatch, HEAD + "-\t1\tcom.example.calendar\n-\t0\tcom.gearbox.fine\n")
    [found] = cfj.failed_job_alerts(RULE)
    assert (found["source"], found["severity"], found["fix_command"]) == ("failed-job", "act", "tail -20 '/x/err.log'")
    assert "com.example.calendar failed on its last run (exit 1)" in found["text"]


def test_a_plist_that_python_cannot_read_still_gives_the_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(cfj, "AGENTS", tmp_path)
    (tmp_path / "com.gearbox.bad.plist").write_bytes(b'<?xml version="1.0"?>\n<!-- run with --flag -->\n<plist/>')
    _launchctl(monkeypatch, HEAD + "-\t1\tcom.gearbox.bad\n")
    [found] = cfj.failed_job_alerts(RULE)
    assert found["fix_command"] is None and "com.gearbox.bad" in found["text"]


@pytest.mark.parametrize("row", [
    "812\t1\tcom.gearbox.runs-again",      # it runs now
    "-\t-15\tcom.gearbox.was-restarted",
    "-\t1\tcom.gearbox.auto-update",       # in the ignore list
    "-\t1\tcom.google.keystone",           # not the owner's job
])
def test_no_alert(monkeypatch, row):
    _launchctl(monkeypatch, HEAD + row + "\n")
    assert cfj.failed_job_alerts(RULE) == []


def test_a_killed_job_is_a_failure(monkeypatch):
    _launchctl(monkeypatch, HEAD + "-\t-9\tcom.gearbox.killed\n")
    assert len(cfj.failed_job_alerts(RULE)) == 1


def test_an_unreadable_list_is_never_read_as_all_good(monkeypatch):
    _launchctl(monkeypatch, "something new\n")
    assert "UNKNOWN" in cfj.failed_job_alerts(RULE)[0]["text"]

    def broken(cmd):
        raise collect_alerts._CmdFailed(False, 3, "")
    monkeypatch.setattr(cfj, "_run_checked", broken)
    assert "UNKNOWN" in cfj.failed_job_alerts(RULE)[0]["text"]


def test_the_real_config_has_the_rule_and_a_reason_for_each_ignored_job():
    rule = json.loads((Path(cfj.__file__).parent / "fleet.config.example.json").read_text(encoding="utf-8"))["failed_jobs"]
    assert "com.gearbox." in rule["prefixes"]
    assert min(len(why) for why in rule["ignore"].values()) > 20  # min() of nothing is an error, not a pass


def test_on_linux_systemd_names_the_failed_jobs(monkeypatch):
    monkeypatch.setattr(cfj.systemd, "ON", True)
    text = "com.gearbox.fleet-snapshot.service loaded failed failed Gearbox job\ncom.gearbox.auto-update.service loaded failed failed x\nother.service loaded failed failed x\n"
    monkeypatch.setattr(cfj, "_run_checked", lambda cmd: SimpleNamespace(out=text))
    [found] = cfj.failed_job_alerts(RULE)
    assert "com.gearbox.fleet-snapshot failed" in found["text"] and found["fix_command"] == "systemctl --user status 'com.gearbox.fleet-snapshot.service'"

    def broken(cmd):
        raise collect_alerts._CmdFailed(False, 1, "")
    monkeypatch.setattr(cfj, "_run_checked", broken)
    assert "UNKNOWN" in cfj.failed_job_alerts(RULE)[0]["text"]
