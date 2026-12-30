"""collect_left_behind.py against stubbed sources — no real ~/.gearbox-state, ~/.claude
or repo checkout touched. Mirrors the fixture style of test_collect_alerts.py."""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_left_behind as cl  # noqa: E402
import collect_paid_jobs as pj  # noqa: E402

NOW = datetime(2026, 9, 19, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_real_transcript_cache(tmp_path, monkeypatch):
    """cost-01: _fired_from_transcripts now writes a per-file cache. Every
    test here must land on a scratch path, never the real ~/.gearbox-state/fleet one."""
    monkeypatch.setattr(cl, "TRANSCRIPT_SCAN_CACHE", tmp_path / "transcript-scan-cache.json")


def _repo_with_skills(tmp_path, skill_names, command_names=(), commit_days_ago=None):
    """A scratch repo with skills/<name>/SKILL.md and commands/<name>.md, each
    committed `commit_days_ago[name]` days before NOW (default: 30)."""
    commit_days_ago = commit_days_ago or {}
    tmp_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    (tmp_path / "skills").mkdir(exist_ok=True)
    (tmp_path / "commands").mkdir(exist_ok=True)
    for name in skill_names:
        d = tmp_path / "skills" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"# {name}\n")
        _commit_dated(tmp_path, f"skills/{name}/SKILL.md",
                       NOW - timedelta(days=commit_days_ago.get(name, 30)))
    for name in command_names:
        f = tmp_path / "commands" / f"{name}.md"
        f.write_text(f"# {name}\n")
        _commit_dated(tmp_path, f"commands/{name}.md",
                       NOW - timedelta(days=commit_days_ago.get(name, 30)))
    return tmp_path


def _commit_dated(repo, relpath, when):
    date_str = when.strftime("%Y-%m-%dT%H:%M:%S")
    subprocess.run(["git", "add", relpath], cwd=repo, check=True)
    env_date = {"GIT_AUTHOR_DATE": date_str, "GIT_COMMITTER_DATE": date_str}
    import os
    subprocess.run(["git", "commit", "-q", "-m", f"add {relpath}"], cwd=repo, check=True,
                    env={**os.environ, **env_date})


def _log_with(tmp_path, records, first_ts="2026-08-01T00:00:00Z"):
    log = tmp_path / "usage.ndjson"
    lines = []
    if first_ts is not None:
        lines.append(json.dumps({"ts": first_ts, "skill": "___marker-only-for-window___"}))
    for r in records:
        lines.append(json.dumps(r))
    log.write_text("\n".join(lines) + "\n")
    return log


# --------------------------------------------------------------------------
# unused_skills_left_behind
# --------------------------------------------------------------------------
def test_unused_skill_older_than_14_days_is_listed_with_the_log_window(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", ["stale-skill", "used-skill"],
                              commit_days_ago={"stale-skill": 30, "used-skill": 30})
    log = _log_with(tmp_path, [{"ts": "2026-09-10T00:00:00Z", "skill": "used-skill"}],
                     first_ts="2026-08-20T00:00:00Z")
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=log,
                                                    claude_dir=empty_claude, repo_root=repo)
    assert alerts == []
    assert len(behind) == 1
    row = behind[0]
    assert row["source"] == "skills"
    assert "stale-skill" in row["items"]
    assert "used-skill" not in row["items"]
    assert "Claude Code" in row["text"] and "Codex" in row["text"]
    expected_days = (NOW - datetime(2026, 8, 20, tzinfo=timezone.utc)).days
    assert f"in {expected_days} days" in row["text"]


def test_missing_log_yields_no_row_and_one_info_alert(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", ["some-skill"])
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=tmp_path / "nope.ndjson",
                                                    claude_dir=empty_claude, repo_root=repo)
    assert behind == []
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "info"
    assert alerts[0]["source"] == "skills"


def test_log_with_no_valid_timestamp_yields_no_row_and_one_info_alert(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", ["some-skill"])
    log = tmp_path / "usage.ndjson"
    log.write_text(json.dumps({"skill": "some-skill", "ts": "not-a-timestamp"}) + "\n")
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=log,
                                                    claude_dir=empty_claude, repo_root=repo)
    assert behind == []
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "info"


def test_skill_with_a_log_entry_is_excluded(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", ["fired-skill"])
    log = _log_with(tmp_path, [{"ts": "2026-09-10T00:00:00Z", "skill": "fired-skill"}])
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=log,
                                                    claude_dir=empty_claude, repo_root=repo)
    assert alerts == []
    assert behind == []  # only skill in the universe fired, so no row at all


def test_skill_added_today_is_excluded_from_the_universe(tmp_path):
    repo = _repo_with_skills(tmp_path / "repo", ["brand-new-skill"], commit_days_ago={"brand-new-skill": 0})
    log = _log_with(tmp_path, [])
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=log,
                                                    claude_dir=empty_claude, repo_root=repo)
    assert alerts == []
    assert behind == []  # the only candidate skill is too new to count


def test_typed_command_bypassing_the_hook_still_counts_as_fired(tmp_path):
    # The recon finding: a typed /command never reaches the hook log, so a
    # transcript scan is the only way to see it fired.
    repo = _repo_with_skills(tmp_path / "repo", [], command_names=["plan-execute", "other-command"])
    log = _log_with(tmp_path, [])  # hook log never saw either command
    claude_dir = tmp_path / "claude"
    proj = claude_dir / "projects" / "some-project"
    proj.mkdir(parents=True)
    (proj / "session.jsonl").write_text(
        json.dumps({"type": "user", "message": {"content": "<command-name>/plan-execute</command-name>"}}) + "\n")

    behind, alerts = cl.unused_skills_left_behind(now=NOW, usage_log_path=log,
                                                    claude_dir=claude_dir, repo_root=repo)
    assert alerts == []
    assert len(behind) == 1
    assert behind[0]["items"] == ["other-command"]


# --------------------------------------------------------------------------
# agents_md_over_codex_limit_left_behind
# --------------------------------------------------------------------------
def test_oversize_agents_md_is_one_row(tmp_path):
    repo_dir = tmp_path / "big-repo"
    repo_dir.mkdir()
    (repo_dir / "AGENTS.md").write_text("x" * 40000)
    config = {"repos": [{"name": "big-repo", "path": str(repo_dir)}]}
    behind = cl.agents_md_over_codex_limit_left_behind(config)
    assert len(behind) == 1
    assert behind[0]["source"] == "agents-md-codex-limit"
    assert "big-repo" in behind[0]["text"] and "40000 bytes" in behind[0]["text"]


def test_small_agents_md_is_not_flagged(tmp_path):
    repo_dir = tmp_path / "small-repo"
    repo_dir.mkdir()
    (repo_dir / "AGENTS.md").write_text("x" * 1000)
    config = {"repos": [{"name": "small-repo", "path": str(repo_dir)}]}
    assert cl.agents_md_over_codex_limit_left_behind(config) == []


def test_missing_agents_md_is_not_a_finding(tmp_path):
    repo_dir = tmp_path / "no-agents-md-repo"
    repo_dir.mkdir()
    config = {"repos": [{"name": "no-agents-md-repo", "path": str(repo_dir)}]}
    assert cl.agents_md_over_codex_limit_left_behind(config) == []


# --------------------------------------------------------------------------
# diagnosis_failures_left_behind (s07, I8): a silent failure loop is visible
# --------------------------------------------------------------------------
def _diagnose_ledger(tmp_path, pairs):
    """A real diagnose ledger: one `started` row per run, then its outcome.

    Written as pairs on purpose — every run writes `started` before its result,
    so a reader that looks at the raw last three rows never sees three errors.
    """
    lines = []
    for index, (event, detail) in enumerate(pairs):
        ts = (NOW - timedelta(hours=len(pairs) - index)).isoformat()
        lines.append(json.dumps({"ts": ts, "event": "started", "alert_key": "k%d" % index}))
        row = {"ts": ts, "event": event, "alert_key": "k%d" % index}
        if event == "error":
            row["error"] = detail
        lines.append(json.dumps(row))
    path = tmp_path / "diagnoses.ndjson"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_three_failed_runs_in_a_row_are_one_row(tmp_path):
    ledger = _diagnose_ledger(tmp_path, [("error", "timeout after 300s")] * 3)
    behind = pj.diagnosis_failures_left_behind(ledger)
    assert len(behind) == 1
    assert behind[0]["source"] == "diagnosis-agent"
    assert "failed 3 runs in a row" in behind[0]["text"]
    assert "timeout after 300s" in behind[0]["text"]


def test_two_failed_runs_are_not_yet_a_row(tmp_path):
    ledger = _diagnose_ledger(tmp_path, [("error", "boom")] * 2)
    assert pj.diagnosis_failures_left_behind(ledger) == []


def test_three_runs_whose_last_outcome_is_ok_are_not_a_row(tmp_path):
    ledger = _diagnose_ledger(tmp_path, [("error", "boom"), ("error", "boom"), ("ok", None)])
    assert pj.diagnosis_failures_left_behind(ledger) == []


def test_an_ok_run_before_three_errors_does_not_hide_them(tmp_path):
    ledger = _diagnose_ledger(tmp_path, [("ok", None), ("error", "a"), ("error", "b"),
                                          ("error", "the last one")])
    behind = pj.diagnosis_failures_left_behind(ledger)
    assert len(behind) == 1
    assert "failed 3 runs in a row" in behind[0]["text"]
    assert "the last one" in behind[0]["text"]


def test_a_missing_ledger_is_not_a_finding(tmp_path):
    assert pj.diagnosis_failures_left_behind(tmp_path / "never-written.ndjson") == []


def _ledger_of(tmp_path, rows):
    """A ledger written row by row, so a test can plant an UNPAIRED `started`."""
    path = tmp_path / "diagnoses.ndjson"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def _finished_pair(event, detail, when, key):
    started = {"ts": when.isoformat(), "event": "started", "alert_key": key}
    row = {"ts": when.isoformat(), "event": event, "alert_key": key}
    if event == "error":
        row["error"] = detail
    return [started, row]


def _started_only(when, key):
    return [{"ts": when.isoformat(), "event": "started", "alert_key": key}]


def _two_errors_then(tmp_path, last_rows):
    return _ledger_of(tmp_path,
                      _finished_pair("error", "boom", NOW - timedelta(hours=3), "k0")
                      + _finished_pair("error", "boom", NOW - timedelta(hours=2), "k1")
                      + last_rows)


def test_an_aborted_run_counts_as_a_failure_and_names_itself(tmp_path):
    """A crash, a kill, or a death while writing the outcome leaves a `started`
    row and nothing else. It is the third failure here, not an invisible one."""
    dead = NOW - timedelta(seconds=pj.diagnose_ledger.ABANDON_AFTER_S + 600)
    behind = pj.diagnosis_failures_left_behind(
        _two_errors_then(tmp_path, _started_only(dead, "k2")), now=NOW)
    assert len(behind) == 1
    assert "failed 3 runs in a row" in behind[0]["text"]
    assert "aborted" in behind[0]["text"]
    assert "never recorded an outcome" in behind[0]["text"]


def test_a_started_row_still_young_enough_to_be_running_is_not_a_failure(tmp_path):
    """The other half of the rule: a run legitimately in flight is not a failure,
    so the same two errors plus a YOUNG `started` row raise nothing."""
    young = NOW - timedelta(seconds=pj.diagnose_ledger.ABANDON_AFTER_S - 60)
    assert pj.diagnosis_failures_left_behind(
        _two_errors_then(tmp_path, _started_only(young, "k2")), now=NOW) == []


def test_three_aborted_runs_alone_are_a_row(tmp_path):
    """The failure loop this collector exists for can consist of aborts only."""
    dead = NOW - timedelta(seconds=pj.diagnose_ledger.ABANDON_AFTER_S + 600)
    rows = []
    for index, minutes in enumerate((30, 20, 10)):
        rows += _started_only(dead - timedelta(minutes=minutes), "k%d" % index)
    behind = pj.diagnosis_failures_left_behind(_ledger_of(tmp_path, rows), now=NOW)
    assert len(behind) == 1
    assert "failed 3 runs in a row" in behind[0]["text"]


def test_a_long_error_is_cut_to_120_characters(tmp_path):
    ledger = _diagnose_ledger(tmp_path, [("error", "x" * 500)] * 3)
    behind = pj.diagnosis_failures_left_behind(ledger)
    assert behind[0]["text"].count("x") == 120


# --------------------------------------------------------------------------
# diagnose_not_run_left_behind (s07 waiver, s12): ledger silence is the signal
# --------------------------------------------------------------------------
def test_an_absent_ledger_is_a_row_saying_diagnosis_never_ran(tmp_path):
    behind = pj.diagnose_not_run_left_behind(tmp_path / "never-written.ndjson", now=NOW)
    assert len(behind) == 1
    assert behind[0]["source"] == "diagnose-not-run"
    assert "never run" in behind[0]["text"]


def test_a_stale_started_row_is_a_row_naming_its_date(tmp_path):
    stale = NOW - timedelta(days=pj.STALE_DIAGNOSE_AFTER_DAYS + 1)
    ledger = _ledger_of(tmp_path, [{"ts": stale.isoformat(), "event": "started", "alert_key": "k0"}])
    behind = pj.diagnose_not_run_left_behind(ledger, now=NOW)
    assert len(behind) == 1
    assert "has not run since" in behind[0]["text"]
    assert stale.date().isoformat() in behind[0]["text"]


def test_a_fresh_started_row_is_not_a_row(tmp_path):
    fresh = NOW - timedelta(hours=1)
    ledger = _ledger_of(tmp_path, [{"ts": fresh.isoformat(), "event": "started", "alert_key": "k0"}])
    assert pj.diagnose_not_run_left_behind(ledger, now=NOW) == []


def test_only_the_newest_started_row_sets_the_date(tmp_path):
    """An old started row beside a fresh one must not still trip the stale check."""
    old = NOW - timedelta(days=30)
    fresh = NOW - timedelta(hours=2)
    ledger = _ledger_of(tmp_path, [
        {"ts": old.isoformat(), "event": "started", "alert_key": "k0"},
        {"ts": fresh.isoformat(), "event": "started", "alert_key": "k1"},
    ])
    assert pj.diagnose_not_run_left_behind(ledger, now=NOW) == []


# --------------------------------------------------------------------------
# collect() wiring
# --------------------------------------------------------------------------
def test_collect_returns_only_left_behind_and_alerts_keys(tmp_path, monkeypatch):
    repo = _repo_with_skills(tmp_path / "repo", [])
    log = _log_with(tmp_path, [])
    empty_claude = tmp_path / "claude-empty"
    (empty_claude / "projects").mkdir(parents=True)
    monkeypatch.setattr(cl, "DEFAULT_USAGE_LOG", log)
    monkeypatch.setattr(cl, "CLAUDE_DIR", empty_claude)
    monkeypatch.setattr(cl, "REPO_ROOT", repo)
    out = cl.collect({"repos": []})
    assert set(out) == {"left_behind", "alerts"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# --------------------------------------------------------------------------
# Silence the owner CHOSE is not a row (land re-gate)
#
# Round 1 of the land gate made a bare `fleet schedule install` arm the free
# jobs only. The direct consequence: the default machine has no paid job,
# and the row above then says "never run" forever -- a tile the kill switch
# does not remove and piling_block() renders with no defer control. So each
# collector asks first whether the owner turned the job off, or never installed
# it. Every case below carries its opposite, or it would pass on any input.
# --------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def armed(tmp_path, monkeypatch):
    """The paid job installed and not disabled — the state where a row is right.

    AUTOUSE, because every test above this line asks a collector for a row, and a
    collector now answers `[]` when the job is off or absent. Without this the whole
    file would depend on whether THIS machine happens to have the jobs installed."""
    launchd = tmp_path / "LaunchAgents"
    launchd.mkdir()
    monkeypatch.setattr(pj.schedule, "LAUNCHD_DIR", str(launchd))
    for label in pj.schedule.JOBS.values():
        (launchd / ("%s.plist" % label)).write_text("<plist/>")
    monkeypatch.setattr(pj.diagnose_ledger, "DISABLED_PATH", tmp_path / "no-such-switch")
    return launchd


def test_the_kill_switch_removes_the_silence_row(tmp_path, monkeypatch, armed):
    """`~/.gearbox-state/fleet/DIAGNOSE_DISABLED` is the documented stop for the paid job.
    A row that survives it cannot be cleared by any means the page offers."""
    empty = _ledger_of(tmp_path, [])
    assert pj.diagnose_not_run_left_behind(empty, now=NOW)      # the control: armed

    switch = tmp_path / "DIAGNOSE_DISABLED"
    switch.write_text("")
    monkeypatch.setattr(pj.diagnose_ledger, "DISABLED_PATH", switch)
    assert pj.diagnose_not_run_left_behind(empty, now=NOW) == []


def test_a_job_that_was_never_installed_is_not_a_row(tmp_path, monkeypatch, armed):
    empty = _ledger_of(tmp_path, [])
    assert pj.diagnose_not_run_left_behind(empty, now=NOW)      # the control: installed

    for plist in armed.iterdir():
        plist.unlink()
    # TRUTH-01: with no plist, schedule.installed() now asks launchd itself before
    # calling a job "not installed" -- so this test injects the CONFIRMED exit 113
    # ("Could not find service") rather than letting it reach the real launchctl.
    monkeypatch.setattr(
        pj.schedule, "LAUNCHCTL_RUNNER",
        lambda argv, capture_output=True, text=False, timeout=None:
            subprocess.CompletedProcess(argv, returncode=pj.schedule.LAUNCHCTL_NOT_LOADED))
    assert pj.diagnose_not_run_left_behind(empty, now=NOW) == []


def test_the_diagnose_row_hands_over_a_command_that_can_clear_it(tmp_path, armed):
    """The row said `diagnose.py --dry-run`, which returns before the reservation and
    writes NO ledger row — so running it left the same row on the next snapshot."""
    rows = pj.diagnose_not_run_left_behind(_ledger_of(tmp_path, []), now=NOW)
    assert "--dry-run" not in rows[0]["fix_command"]
    assert rows[0]["fix_command"].endswith("diagnose.py")


# --------------------------------------------------------------------------
# What a silence row may still claim (land re-gate round 3)
# --------------------------------------------------------------------------
def test_a_healthy_day_with_nothing_to_diagnose_is_not_silence(tmp_path, armed):
    """A `checked` row is what diagnose.py writes when it screened the snapshot and
    found no eligible alert. Reading `started` rows alone said "diagnosis has never
    run" about a job that ran every day, and the command the row offered could not
    clear it. The control below is the same call with no row at all."""
    ledger = _ledger_of(tmp_path, [{"ts": NOW.isoformat(), "event": "checked",
                                    "eligible": 0, "skipped": 4}])
    assert pj.diagnose_not_run_left_behind(ledger, now=NOW) == []
    rows = pj.diagnose_not_run_left_behind(_ledger_of(tmp_path, []), now=NOW)
    assert len(rows) == 1 and "never run" in rows[0]["text"]


def test_a_checked_row_goes_stale_like_a_started_row(tmp_path, armed):
    """It proves the job RAN, not that it is current."""
    old = NOW - timedelta(days=pj.STALE_DIAGNOSE_AFTER_DAYS + 2)
    ledger = _ledger_of(tmp_path, [{"ts": old.isoformat(), "event": "checked",
                                    "eligible": 0}])
    rows = pj.diagnose_not_run_left_behind(ledger, now=NOW)
    assert len(rows) == 1
    assert "has not run since" in rows[0]["text"]


def test_a_shell_variable_does_not_hide_a_row_the_scheduled_job_still_spends_on(
        tmp_path, monkeypatch, armed):
    """`FLEET_DIAGNOSE=off` stops a MANUAL run in that one terminal. A launchd job
    never reads the terminal's variables, so it keeps its schedule and keeps spending
    — and the page rendered from that terminal removed the paid-job rows. The switch
    that stops a scheduled job is the file, and only the file may clear these rows."""
    empty = _ledger_of(tmp_path, [])
    monkeypatch.setenv("FLEET_DIAGNOSE", "off")
    assert pj.diagnose_not_run_left_behind(empty, now=NOW)          # the row survives
    # The control: the FILE still removes the row, exactly as the README documents.
    switch = tmp_path / "DIAGNOSE_DISABLED"
    switch.write_text("")
    monkeypatch.setattr(pj.diagnose_ledger, "DISABLED_PATH", switch)
    assert pj.diagnose_not_run_left_behind(empty, now=NOW) == []


def test_the_diagnose_row_refreshes_the_snapshot_before_it_diagnoses(tmp_path, armed):
    """The diagnosis refuses a snapshot over 26 hours old and writes no row, so on a
    page rendered from a stale snapshot the offered command refused and the row stood.
    The refresh is the first half of a command that can clear its own row."""
    rows = pj.diagnose_not_run_left_behind(_ledger_of(tmp_path, []), now=NOW)
    assert len(rows) == 1
    command = rows[0]["fix_command"]
    assert command.index("fleet snapshot") < command.index("diagnose.py")
    assert "--dry-run" not in command


def test_the_failure_streak_row_obeys_the_kill_switch_too(tmp_path, monkeypatch, armed):
    """The README says the switch file stops the paid job. It removed the silence
    row and left this one, which an off job can never clear."""
    errors = [{"ts": (NOW - timedelta(hours=h)).isoformat(), "event": "error",
               "alert_key": "k%d" % h, "error": "boom"}
              for h in range(pj.diagnose_ledger.FAIL_STREAK, 0, -1)]
    ledger = _ledger_of(tmp_path, errors)
    assert pj.diagnosis_failures_left_behind(ledger, now=NOW)        # the control: armed
    switch = tmp_path / "DIAGNOSE_DISABLED"
    switch.write_text("")
    monkeypatch.setattr(pj.diagnose_ledger, "DISABLED_PATH", switch)
    assert pj.diagnosis_failures_left_behind(ledger, now=NOW) == []


def test_observed_failures_are_reported_even_when_the_job_is_not_installed(
        tmp_path, monkeypatch, armed):
    """A failure that already happened is evidence whoever started the run. Gating this
    row on installation hid three real failures in a row on a machine where the launchd
    job is not installed — the state of this machine today. Only the switch silences it."""
    errs = [{"ts": (NOW - timedelta(hours=h)).isoformat(), "event": "error",
             "alert_key": "k%d" % h, "error": "boom"} for h in (3, 2, 1)]
    ledger = _ledger_of(tmp_path, errs)
    assert pj.diagnosis_failures_left_behind(ledger, now=NOW)       # the control
    for plist in armed.iterdir():
        plist.unlink()
    rows = pj.diagnosis_failures_left_behind(ledger, now=NOW)
    assert len(rows) == 1
    assert "failed 3 runs in a row" in rows[0]["text"]
    # The switch still silences it: an off job cannot be made to succeed.
    switch = tmp_path / "DIAGNOSE_DISABLED"
    switch.write_text("")
    monkeypatch.setattr(pj.diagnose_ledger, "DISABLED_PATH", switch)
    assert pj.diagnosis_failures_left_behind(ledger, now=NOW) == []
