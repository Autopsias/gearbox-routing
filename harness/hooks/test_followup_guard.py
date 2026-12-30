"""followup-guard.py: which timers it refuses."""
import json
import runpy
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "followup-guard.py"
verdict = runpy.run_path(str(HOOK))["verdict"]
AT = datetime(2026, 12, 8, 15, 0)


def test_a_one_shot_due_tomorrow_is_refused_and_names_the_ledger():
    r = verdict({"cron": "7 9 9 12 *", "recurring": False}, AT)
    assert r and "followup.py add" in r and "2026-12-09 09:07" in r


def test_short_waits_recurring_polls_and_unpinned_crons_pass():
    assert verdict({"cron": "7 20 8 12 *", "recurring": False}, AT) is None   # 5 h ahead
    assert verdict({"cron": "7 9 9 12 *"}, AT) is None                         # recurring by default
    assert verdict({"cron": "*/5 * * * *", "recurring": False}, AT) is None


def test_a_date_already_past_this_year_means_next_year():
    assert "2027-01-05" in verdict({"cron": "0 9 5 1 *", "recurring": False}, AT)


def test_a_time_already_passed_today_says_so():
    r = verdict({"cron": "50 14 8 12 *", "recurring": False}, AT)
    assert r and "14:50 already passed today" in r and "now 15:00" in r and "more than 6 hours" not in r


def test_the_hook_prints_a_deny_and_fails_open_on_junk():
    ev = {"tool_name": "CronCreate", "tool_input": {"cron": "7 9 1 1 *", "recurring": False}}
    out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    junk = subprocess.run([sys.executable, str(HOOK)], input="{not json", capture_output=True, text=True)
    assert junk.returncode == 0 and junk.stdout == ""
