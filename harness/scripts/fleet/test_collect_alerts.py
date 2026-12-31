"""collect_alerts.py against stubbed sources — no real brain/gearbox/govrun call.

Each source is swapped for a fake: a `brain` on a scratch PATH, a `gearbox` stub
script, a `govrun.py`/`routing-cadence-check.py` under a scratch REPO_ROOT, and a
scratch CLAUDE_DIR git repo for the memory-notes left-behind check. Nothing here
touches the real ~/.claude or ~/.gearbox-state.
"""

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_alerts as ca  # noqa: E402


def _stub(path, body, shebang="#!/bin/bash"):
    path.write_text(f"{shebang}\n{body}\n")
    path.chmod(0o755)
    return path


# --------------------------------------------------------------------------
# 1. brain alerts --one-line
# --------------------------------------------------------------------------
def test_no_brain_tool_gives_no_alert(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))  # empty dir: no `brain` anywhere
    assert ca.brain_alerts() == []


def test_brain_known_banner_is_a_warn_alert(tmp_path, monkeypatch):
    _stub(tmp_path / "brain", "echo 'your-vault: 3 thing(s) need you'")
    monkeypatch.setenv("PATH", str(tmp_path))
    alerts = ca.brain_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "warn"
    assert "3 thing(s) need you" in alerts[0]["text"]


def test_brain_exit_1_is_an_act_alert(tmp_path, monkeypatch):
    _stub(tmp_path / "brain", "echo 'boom' >&2\nexit 1")
    monkeypatch.setenv("PATH", str(tmp_path))
    alerts = ca.brain_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "boom" in alerts[0]["text"]


def test_brain_nonzero_exit_with_no_output_is_not_silently_healthy(tmp_path, monkeypatch):
    # Nonzero exit with NOTHING on stdout or stderr — indistinguishable from
    # the healthy "empty banner" case by output alone; only the exit code
    # tells them apart. Checked per the orchestrator's callout (line ~102).
    _stub(tmp_path / "brain", "exit 1")
    monkeypatch.setenv("PATH", str(tmp_path))
    alerts = ca.brain_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "UNKNOWN" in alerts[0]["text"]


def test_a_slow_brain_is_not_a_sick_brain(tmp_path, monkeypatch):
    _stub(tmp_path / "brain", "/bin/sleep 0.5")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(ca, "CMD_TIMEOUT_S", 0.1)
    assert ca.brain_alerts() == []


def test_brain_empty_banner_is_healthy(tmp_path, monkeypatch):
    _stub(tmp_path / "brain", "exit 0")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert ca.brain_alerts() == []


# --------------------------------------------------------------------------
# 2. routing-cadence-check.py
# --------------------------------------------------------------------------
def _repo_root_with(tmp_path, hooks=None, scripts=None):
    (tmp_path / "hooks").mkdir(exist_ok=True)
    (tmp_path / "scripts").mkdir(exist_ok=True)
    if hooks:
        _stub(tmp_path / "hooks" / "routing-cadence-check.py", hooks, shebang="#!/usr/bin/env python3")
    if scripts:
        _stub(tmp_path / "scripts" / "govrun.py", scripts, shebang="#!/usr/bin/env python3")
    return tmp_path


def test_routing_cadence_nudge_becomes_a_warn_alert(tmp_path, monkeypatch):
    body = 'print(\'{"systemMessage": "ledger rotated or truncated"}\')'
    _repo_root_with(tmp_path, hooks=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.routing_cadence_alerts()
    assert len(alerts) == 1
    assert alerts[0]["fix_command"] == "/routing-retro"
    assert "ledger rotated" in alerts[0]["text"]


def test_routing_cadence_silent_is_healthy(tmp_path, monkeypatch):
    _repo_root_with(tmp_path, hooks="pass")
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    assert ca.routing_cadence_alerts() == []


def test_routing_cadence_stderr_on_success_is_not_silently_healthy(tmp_path, monkeypatch):
    # exit 0, nothing on stdout — a success that still warns on stderr must
    # not read as "no nudge due" (rework finding 3).
    body = 'import sys\nprint("careful: mean_record_size looks stale", file=sys.stderr)'
    _repo_root_with(tmp_path, hooks=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.routing_cadence_alerts()
    assert len(alerts) == 1
    assert "mean_record_size looks stale" in alerts[0]["text"]


def test_routing_cadence_nonzero_exit_with_normal_looking_stdout_is_not_silently_healthy(tmp_path, monkeypatch):
    # Nonzero exit whose stdout is a perfectly well-formed nudge payload —
    # must still raise on the exit code, not on whether the JSON parses.
    body = ('print(\'{"systemMessage": "ledger rotated or truncated"}\')\n'
            'import sys; sys.exit(1)\n')
    _repo_root_with(tmp_path, hooks=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.routing_cadence_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "failed" in alerts[0]["text"]
    assert "ledger rotated" in alerts[0]["text"]


# --------------------------------------------------------------------------
# 3. gearbox drift
# --------------------------------------------------------------------------
DRIFT_OUTPUT = """gearbox drift @ 2026-09-14T00:00:00Z   CLAUDE_DIR=/tmp/x
  HEAD abc1234   upstream origin/main (remote-tracking ref, not fetched)
  unpushed local commits: 0

MACHINE-CHURN (binary-written — auto-harvested with provenance): 1
    settings.json   [churn: modelSettings.foo]
TRIAGE        (untracked, outside every known surface — never auto-added): 1
    some/new/file.txt

codex render target: /tmp/.codex/skills
  managed skills: foo
  HOTFIX  present in the target, not rendered by the source (blocks a deploy): 1
      foo/extra.md
          target /tmp/.codex/skills/foo/extra.md
          source skills/foo/codex/extra.md
"""


# A COMPLETE clean report: the header, the main-tree verdict and the codex
# verdict. `clean — nothing to classify` on its own is a fragment, and a
# fragment is what the collector must refuse to call healthy.
DRIFT_CLEAN = """gearbox drift @ 2026-09-14T00:00:00Z   CLAUDE_DIR=/tmp/x
  HEAD abc1234   upstream origin/main (remote-tracking ref, not fetched)
  unpushed local commits: 0

clean — nothing to classify

codex render target: /tmp/.codex/skills
  managed skills: foo
  clean — every rendered file matches its source
"""


def _drift_stub(tmp_path, report, tail="exit 0"):
    return _stub(tmp_path / "gearbox", f"cat <<'EOF'\n{report}EOF\n{tail}")


def test_gearbox_drift_maps_each_class_to_its_own_fix(tmp_path, monkeypatch):
    stub = _stub(tmp_path / "gearbox", f"cat <<'EOF'\n{DRIFT_OUTPUT}EOF\nexit 1")
    monkeypatch.setattr(ca, "GEARBOX", str(stub))
    alerts = ca.gearbox_drift_alerts()
    by_source_text = {a["text"]: a for a in alerts}
    churn = next(a for t, a in by_source_text.items() if "MACHINE-CHURN" in t)
    triage = next(a for t, a in by_source_text.items() if "TRIAGE" in t)
    extra = next(a for t, a in by_source_text.items() if "codex render target" in t)
    assert churn["severity"] == "info" and churn["fix_command"] == "gearbox harvest"
    assert triage["severity"] == "warn" and "git -C ~/.claude add" in triage["fix_command"]
    assert extra["severity"] == "act" and "render manifest" in extra["fix_command"]


def test_gearbox_drift_clean_is_healthy(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "GEARBOX", str(_drift_stub(tmp_path, DRIFT_CLEAN)))
    assert ca.gearbox_drift_alerts() == []


def test_gearbox_drift_has_more_time_than_a_quick_command(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "CMD_TIMEOUT_S", 0.2)
    monkeypatch.setattr(ca, "GEARBOX", str(_drift_stub(tmp_path, DRIFT_CLEAN, "sleep 1")))
    assert ca.gearbox_drift_alerts() == []


def test_gearbox_drift_nonzero_exit_with_no_output_is_not_silently_healthy(tmp_path, monkeypatch):
    # A failed command with nothing on stdout or stderr must still raise —
    # silence here previously read as "clean fleet" (rework finding 1).
    stub = _stub(tmp_path / "gearbox", "exit 1")
    monkeypatch.setattr(ca, "GEARBOX", str(stub))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "exited 1" in alerts[0]["text"]


def test_gearbox_drift_nonzero_exit_with_clean_looking_stdout_is_not_silently_healthy(tmp_path, monkeypatch):
    # Nonzero exit whose stdout still contains the word "clean" — this is the
    # exact shape that escaped review twice (S02 rework, finding 1 of 2).
    stub = _stub(tmp_path / "gearbox",
                  "echo 'partial run before a crash, mostly clean so far'\nexit 1")
    monkeypatch.setattr(ca, "GEARBOX", str(stub))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "exited 1" in alerts[0]["text"]
    assert "clean so far" in alerts[0]["text"]


# --------------------------------------------------------------------------
# 4. govrun --status
# --------------------------------------------------------------------------
GOVRUN_DISARMED_BLOCKED = """govrun status
state dir: /tmp/gov
slot shared workers=4 classes=ci,interactive HELD pid=123 alive class=ci queued=1.0s since=2026 cmd=heavy
budget: ci=4 interactive=4 (per class) | machine total=4 workers | hook literal=4 | AGREE
enforcement: DISARMED - no hook file
hook: wired=no file=/x exists=no executable=no settings=/y
"""


GOVRUN_HEALTHY = ('print("govrun status")\n'
                  'print("slot shared workers=4 classes=ci,interactive FREE")\n'
                  'print("budget: ci=4 (per class) | machine total=4 workers | hook literal=4 | AGREE")\n'
                  'print("enforcement: ARMED")\n'
                  'print("hook: wired=yes file=/x exists=yes executable=yes settings=/y")\n')


def test_govrun_disarmed_and_blocked_slot_each_become_an_alert(tmp_path, monkeypatch):
    body = f'import sys\nprint("""{GOVRUN_DISARMED_BLOCKED}""", end="")'
    _repo_root_with(tmp_path, scripts=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 2
    assert all(a["source"] == "govrun" and a["severity"] == "act" for a in alerts)
    texts = " ".join(a["text"] for a in alerts)
    assert "blocked" in texts and "DISARMED" in texts


def _held(minutes, word="alive"):
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    return ca._govrun_status_alerts(f"slot shared workers=4 classes=ci HELD pid=1 {word} class=ci queued=1.2s since={since} cmd=x", "fix")


def test_a_test_run_that_works_is_no_alert():
    assert _held(1) == []


@pytest.mark.planted("scripts/fleet/collect_alerts.py", "total_seconds() < SLOT_STUCK_S", "total_seconds() > 0")
def test_a_slot_held_too_long_is_an_alert():
    assert "is blocked" in _held(61)[0]["text"]


def test_govrun_unparseable_output_is_unknown(tmp_path, monkeypatch):
    _repo_root_with(tmp_path, scripts='print("not govrun output at all")')
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert "UNKNOWN" in alerts[0]["text"]


def test_govrun_nonzero_exit_with_normal_looking_stdout_is_not_silently_healthy(tmp_path, monkeypatch):
    # Nonzero exit whose stdout still contains "govrun status" and a healthy
    # ARMED/FREE line — this is the exact shape that escaped review twice
    # (S02 rework, finding 2 of 2).
    body = ('print("govrun status")\n'
            'print("slot shared workers=4 classes=ci FREE")\n'
            'print("enforcement: ARMED")\n'
            'import sys; sys.exit(1)\n')
    _repo_root_with(tmp_path, scripts=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "UNKNOWN" in alerts[0]["text"]
    assert "exited 1" in alerts[0]["text"]


def test_govrun_armed_and_free_is_healthy(tmp_path, monkeypatch):
    body = ('print("govrun status")\n'
            'print("slot shared workers=4 classes=ci FREE")\n'
            'print("budget: ci=4 (per class) | machine total=4 workers | hook literal=4 | AGREE")\n'
            'print("enforcement: ARMED")\n')
    _repo_root_with(tmp_path, scripts=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    assert ca.govrun_alerts() == []


# --------------------------------------------------------------------------
# 5. left behind
# --------------------------------------------------------------------------
def test_stale_plans_left_behind_counts_only_stale_plans():
    plans = [{"repo": "r1", "plan": "p1", "stale": True},
             {"repo": "r1", "plan": "p2", "stale": False}]
    out = ca.stale_plans_left_behind(plans)
    assert len(out) == 1
    assert out[0]["count"] == 1 and out[0]["items"] == ["r1/p1"]


def test_stale_plans_left_behind_empty_when_none_stale():
    assert ca.stale_plans_left_behind([{"repo": "r1", "plan": "p1", "stale": False}]) == []


def test_misroutes_left_behind_only_counts_recent_entries(tmp_path, monkeypatch):
    md = tmp_path / "MISROUTES.md"
    md.write_text("### 2020-01-01 — an old entry\n"
                   f"{ca.datetime.now(ca.timezone.utc).strftime('%Y-%m-%d')} a fresh entry\n")
    monkeypatch.setattr(ca, "MISROUTES", md)
    out = ca.misroutes_left_behind(ca.datetime.now(ca.timezone.utc))
    assert len(out) == 1
    assert out[0]["count"] == 1


def test_misroutes_left_behind_absent_file_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "MISROUTES", tmp_path / "nope.md")
    assert ca.misroutes_left_behind(ca.datetime.now(ca.timezone.utc)) == []


# --------------------------------------------------------------------------
# collect() end-to-end wiring
# --------------------------------------------------------------------------
def test_collect_returns_only_alerts_and_left_behind_keys(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _stub(tmp_path / "brain", "exit 0")
    # tmp_path first: shadows any real `brain` further down PATH, without hiding git.
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    _repo_root_with(tmp_path, hooks="pass", scripts=GOVRUN_HEALTHY)
    monkeypatch.setattr(ca, "GEARBOX",
                        str(_stub(tmp_path / "gb", f"cat <<'EOF'\n{DRIFT_CLEAN}EOF\nexit 0")))
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ca, "MISROUTES", tmp_path / "nope.md")
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    out = ca.collect({"snapshot": {"plans": []}})
    assert set(out) == {"alerts", "left_behind"}
    assert out["alerts"] == [] and out["left_behind"] == []


# --------------------------------------------------------------------------
# The shape that escaped review three times: exit 0, normal-looking stdout,
# something on stderr. One test per call site — the defect moved between call
# sites each time, so a test on only the reported one proves nothing. The
# success path is shared now (_Ok.fold), and these are what hold it shared.
# --------------------------------------------------------------------------
STDERR_NOTE = "warning: index is 3 days stale"


def test_brain_stderr_on_a_healthy_looking_run_is_surfaced(tmp_path, monkeypatch):
    _stub(tmp_path / "brain", f"echo 'your-vault: 3 thing(s) need you'\necho '{STDERR_NOTE}' >&2")
    monkeypatch.setenv("PATH", str(tmp_path))
    alerts = ca.brain_alerts()
    assert len(alerts) == 1
    assert "3 thing(s) need you" in alerts[0]["text"]
    assert STDERR_NOTE in alerts[0]["text"]


def test_routing_cadence_stderr_beside_a_normal_nudge_is_surfaced(tmp_path, monkeypatch):
    body = ('import sys\n'
            'print(\'{"systemMessage": "ledger rotated or truncated"}\')\n'
            f'print("{STDERR_NOTE}", file=sys.stderr)\n')
    _repo_root_with(tmp_path, hooks=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.routing_cadence_alerts()
    assert len(alerts) == 1
    assert "ledger rotated" in alerts[0]["text"]
    assert STDERR_NOTE in alerts[0]["text"]


def test_gearbox_drift_stderr_beside_a_clean_run_is_not_silently_healthy(tmp_path, monkeypatch):
    # Finding 1 of this rework: exit 0 and stdout says "clean", so every earlier
    # version returned healthy without ever looking at stderr.
    monkeypatch.setattr(ca, "GEARBOX",
                        str(_drift_stub(tmp_path, DRIFT_CLEAN, f"echo '{STDERR_NOTE}' >&2")))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["source"] == "gearbox-drift"
    assert STDERR_NOTE in alerts[0]["text"]


def test_gearbox_drift_stderr_rides_along_with_real_parsed_drift(tmp_path, monkeypatch):
    # The other half of the same rule, and the half that must not undo the
    # verified special case: drift exits 1 on real drift, the parsed classes
    # still become their own alerts, and stderr is carried, not dropped.
    stub = _stub(tmp_path / "gearbox", f"cat <<'EOF'\n{DRIFT_OUTPUT}EOF\necho '{STDERR_NOTE}' >&2\nexit 1")
    monkeypatch.setattr(ca, "GEARBOX", str(stub))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 3  # churn + triage + codex extra, as the exit-1 test asserts
    assert STDERR_NOTE in " ".join(a["text"] for a in alerts)


def test_govrun_stderr_beside_armed_and_free_is_not_silently_healthy(tmp_path, monkeypatch):
    # Finding 2 of this rework: exit 0 with recognisable ARMED/FREE stdout, so
    # every earlier version parsed stdout and never examined stderr.
    body = ('import sys\n'
            'print("govrun status")\n'
            'print("slot shared workers=4 classes=ci FREE")\n'
            'print("enforcement: ARMED")\n'
            f'print("{STDERR_NOTE}", file=sys.stderr)\n')
    _repo_root_with(tmp_path, scripts=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert alerts[0]["source"] == "govrun"
    assert STDERR_NOTE in alerts[0]["text"]


def test_memory_notes_stderr_on_a_normal_git_status_is_surfaced(tmp_path, monkeypatch):
    # The fifth call site. Its finding is a left_behind rather than an alert,
    # which is exactly how a per-caller success path would lose stderr here.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _stub(fake_bin / "git",
          f"echo '?? projects/proj1/memory/note.md'\necho '{STDERR_NOTE}' >&2")
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    behind, alerts = ca.memory_notes_left_behind()
    assert len(behind) == 1 and behind[0]["count"] == 1
    assert len(alerts) == 1
    assert STDERR_NOTE in alerts[0]["text"]


# --- the fourth shape: a run that succeeded and answered only HALF ----------
# Exit 0, nothing on stderr, output that starts like the real thing and stops.
# The three rounds before this one each closed one route from an incomplete
# answer to a healthy verdict; these hold the structural check that closes the
# shape itself, at both call sites that have a format to demand.

def test_govrun_truncated_before_enforcement_is_not_healthy(tmp_path, monkeypatch):
    # The reported finding, exactly: a header and a slot line, then nothing.
    # There is no enforcement verdict to read, so health is UNKNOWN, not fine.
    body = ('print("govrun status")\n'
            'print("slot shared workers=4 classes=ci,interactive FREE")\n')
    _repo_root_with(tmp_path, scripts=body)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "UNKNOWN" in alerts[0]["text"] and "enforcement" in alerts[0]["text"]


def test_govrun_without_slot_details_is_not_healthy(tmp_path, monkeypatch):
    # The other half of the same finding: an enforcement verdict and no slots.
    # A blocked slot is one of the two things this source exists to report, so
    # an answer with no slot in it is not an answer.
    _repo_root_with(tmp_path, scripts='print("govrun status")\nprint("enforcement: ARMED")')
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act" and "slot" in alerts[0]["text"]


def test_govrun_header_alone_is_not_healthy(tmp_path, monkeypatch):
    _repo_root_with(tmp_path, scripts='print("govrun status")')
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1 and alerts[0]["severity"] == "act"


def test_govrun_complete_report_is_still_healthy(tmp_path, monkeypatch):
    # The known positive for the check above: a whole, healthy report must stay
    # silent, or the fix is just a permanent false alarm.
    _repo_root_with(tmp_path, scripts=GOVRUN_HEALTHY)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    assert ca.govrun_alerts() == []


def test_gearbox_drift_truncated_before_the_codex_section_is_not_healthy(tmp_path, monkeypatch):
    # The same shape at the sibling call site: the main tree says clean and the
    # report stops, so the codex render target was never reported on at all.
    report = DRIFT_CLEAN.split("codex render target:")[0]
    monkeypatch.setattr(ca, "GEARBOX", str(_drift_stub(tmp_path, report)))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act"
    assert "codex render target" in alerts[0]["text"]


def test_gearbox_drift_class_line_without_a_count_is_not_silently_healthy(tmp_path, monkeypatch):
    # A dirty class whose count will not parse used to be dropped on the floor,
    # which left a churn-only report (exit 0) reading completely clean.
    report = DRIFT_CLEAN.replace(
        "clean — nothing to classify",
        "MACHINE-CHURN (binary-written — auto-harvested with provenance): many")
    monkeypatch.setattr(ca, "GEARBOX", str(_drift_stub(tmp_path, report)))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "act" and "could not read" in alerts[0]["text"]


def test_gearbox_drift_unmapped_codex_class_is_not_dropped(tmp_path, monkeypatch):
    # `stale` is a real gearbox-codex kind this mapping does not name, and it
    # exits 0 — so dropping it was the same silent pass. Per the item spec the
    # fix is `gearbox drift` with the class, never `gearbox harvest`.
    report = DRIFT_CLEAN.replace(
        "  clean — every rendered file matches its source",
        "  stale   target still matches the revision it was rendered at (render fixes): 2")
    monkeypatch.setattr(ca, "GEARBOX", str(_drift_stub(tmp_path, report)))
    alerts = ca.gearbox_drift_alerts()
    assert len(alerts) == 1
    assert alerts[0]["fix_command"].startswith("gearbox drift")
    assert "harvest" not in alerts[0]["fix_command"]


def test_json_rows_that_are_not_objects_are_skipped_not_crashes():
    # `null`, a list and a bare number all parse fine and then have no .get().
    # The dispatch-audit half of this now lives in
    # test_collect_dispatch_audit.py, next to the collector it moved to.
    assert ca._cadence_text("null") == "null"  # the remaining call site


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


GOVRUN_UNKNOWN_SLOT = ('print("govrun status")\n'
                       'print("slot shared workers=4 classes=ci,interactive SPINNING")\n'
                       'print("budget: ci=4 (per class) | machine total=4 workers | '
                       'hook literal=4 | AGREE")\n'
                       'print("enforcement: ARMED")\n'
                       'print("hook: wired=yes file=/x exists=yes executable=yes settings=/y")\n')


def test_govrun_slot_state_this_page_does_not_know_is_not_silently_healthy(tmp_path, monkeypatch):
    _repo_root_with(tmp_path, scripts=GOVRUN_UNKNOWN_SLOT)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    alerts = ca.govrun_alerts()
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "warn" and "SPINNING" in alerts[0]["text"]


def test_a_free_govrun_slot_stays_quiet(tmp_path, monkeypatch):
    """The known positive for the test above: a healthy slot raises nothing."""
    _repo_root_with(tmp_path, scripts=GOVRUN_HEALTHY)
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    assert ca.govrun_alerts() == []


# --------------------------------------------------------------------------
# 6. live_probe heartbeats (collect_live_probes.py)
# --------------------------------------------------------------------------
import json  # noqa: E402

import jsonschema  # noqa: E402

import alerts as fleet_alerts  # noqa: E402
import collect_live_probes as clp  # noqa: E402
import schedule  # noqa: E402
import snapshot  # noqa: E402

NOW_UTC = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def _probe_env(tmp_path, monkeypatch, *, installed=True):
    probes_dir = tmp_path / "probes"
    probes_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(clp, "PROBES_ROOT", probes_dir)
    monkeypatch.setattr(schedule, "JOBS", {**schedule.JOBS, "live-probes": "com.gearbox.live-probes"})
    monkeypatch.setattr(schedule, "installed", lambda name: installed)
    return probes_dir


def _probe_config(hb_path, name="prod-app", max_age_hours=30, fix_command="python3 probe.py"):
    return {"live_probes": [{"name": name, "heartbeat": str(hb_path),
                             "max_age_hours": max_age_hours, "fix_command": fix_command}]}


def _write_hb(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def _validate_alert_schema(alert, now=NOW_UTC):
    schema = snapshot.load_schema()
    alert_schema = {"$defs": schema["$defs"], "$ref": "#/$defs/alert"}
    jsonschema.Draft202012Validator(alert_schema).validate({**alert, "first_seen": now.isoformat()})


def test_live_probe_healthy_fresh_heartbeat_is_silent(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "app.json"
    _write_hb(hb, {"ts": (NOW_UTC - timedelta(hours=1)).isoformat(), "status": "ok", "summary": "all green"})
    assert clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC) == []
    assert not (probes_dir / clp.ARCHIVE_FILENAME).exists()


def test_live_probe_silent_when_job_unregistered_or_uninstalled(tmp_path, monkeypatch):
    probes_dir = tmp_path / "probes"
    probes_dir.mkdir()
    monkeypatch.setattr(clp, "PROBES_ROOT", probes_dir)
    monkeypatch.setattr(schedule, "JOBS", {k: v for k, v in schedule.JOBS.items() if k != "live-probes"})
    assert clp.live_probe_alerts(_probe_config(probes_dir / "missing.json")) == []

    _probe_env(tmp_path, monkeypatch, installed=False)
    assert clp.live_probe_alerts(_probe_config(probes_dir / "missing.json")) == []


@pytest.mark.parametrize("delta", [timedelta(minutes=10), timedelta(days=30)])
def test_future_dated_ok_heartbeat_raises_act(tmp_path, monkeypatch, delta):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "app.json"
    _write_hb(hb, {"ts": (NOW_UTC + delta).isoformat(), "status": "ok", "summary": "future ok"})
    found = clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC)
    assert len(found) == 1 and found[0]["source"] == "live-probe" and found[0]["severity"] == "act"
    assert found[0]["repo"] == "prod-app" and "future" in found[0]["text"]


def test_live_probe_alert_archived_survives_recovery(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "app.json"
    _write_hb(hb, {"ts": NOW_UTC.isoformat(), "status": "fail", "summary": "HTTP 503 on /health"})
    found = clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act" and found[0]["repo"] == "prod-app"

    archive = probes_dir / clp.ARCHIVE_FILENAME
    rows = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1 and rows[0]["repo"] == "prod-app" and rows[0]["reason"] == "probe_failed"

    later = NOW_UTC + timedelta(hours=1)
    _write_hb(hb, {"ts": later.isoformat(), "status": "ok", "summary": "recovered"})
    assert clp.live_probe_alerts(_probe_config(hb), now=later) == []
    assert [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines() if line.strip()] == rows


def test_live_probe_fail_stale_and_missing_raise_act_with_valid_schema(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "app.json"
    _write_hb(hb, {"ts": NOW_UTC.isoformat(), "status": "fail", "summary": "timeout"})
    found_fail = clp.live_probe_alerts(_probe_config(hb, name="your-workspace-app"), now=NOW_UTC)
    assert len(found_fail) == 1 and found_fail[0]["repo"] == "your-workspace-app" and "timeout" in found_fail[0]["text"]
    _validate_alert_schema(found_fail[0])

    _write_hb(hb, {"ts": (NOW_UTC - timedelta(hours=31)).isoformat(), "status": "ok", "summary": "old"})
    found_stale = clp.live_probe_alerts(_probe_config(hb, max_age_hours=30), now=NOW_UTC)
    assert len(found_stale) == 1 and "stale" in found_stale[0]["text"]

    found_missing = clp.live_probe_alerts(_probe_config(probes_dir / "does-not-exist.json"), now=NOW_UTC)
    assert len(found_missing) == 1 and "missing" in found_missing[0]["text"]


@pytest.mark.parametrize("raw", [
    "{not-json",
    "[]",
    json.dumps({"ts": "2026-12-07T12:00:00+00:00", "status": "ok"}),
    json.dumps({"ts": "2026-12-07T12:00:00", "status": "ok", "summary": "naive ts"}),
])
def test_live_probe_malformed_or_naive_json_raises_act(tmp_path, monkeypatch, raw):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "bad.json"
    hb.write_text(raw, encoding="utf-8")
    found = clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act" and found[0]["source"] == "live-probe"


def test_live_probe_path_traversal_and_symlink_escape_raise_act(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    outside = tmp_path / "outside.json"
    _write_hb(outside, {"ts": NOW_UTC.isoformat(), "status": "ok", "summary": "escaped"})

    found_dotdot = clp.live_probe_alerts(_probe_config(probes_dir / ".." / "outside.json"), now=NOW_UTC)
    assert len(found_dotdot) == 1 and "escapes" in found_dotdot[0]["text"]

    sym = probes_dir / "link.json"
    sym.symlink_to(outside)
    found_sym = clp.live_probe_alerts(_probe_config(sym), now=NOW_UTC)
    assert len(found_sym) == 1 and "escapes" in found_sym[0]["text"]


def test_live_probe_archive_prunes_only_entries_strictly_older_than_90_days(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    archive = probes_dir / clp.ARCHIVE_FILENAME
    old_rec = {"ts": (NOW_UTC - timedelta(days=91)).isoformat(), "repo": "old", "source": "live-probe",
               "severity": "act", "text": "expired", "reason": "stale"}
    recent_rec = {"ts": (NOW_UTC - timedelta(days=89)).isoformat(), "repo": "recent", "source": "live-probe",
                  "severity": "act", "text": "kept", "reason": "stale"}
    archive.write_text(json.dumps(old_rec) + "\n" + json.dumps(recent_rec) + "\n", encoding="utf-8")

    clp.live_probe_alerts(_probe_config(probes_dir / "missing.json", name="new-app"), now=NOW_UTC)
    rows = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [r["repo"] for r in rows] == ["recent", "new-app"]


def test_live_probe_source_words_defined_in_alerts():
    assert "live-probe" in fleet_alerts.SOURCE_WORDS
    assert fleet_alerts.source_words("live-probe") != "Notes from live-probe"


def test_live_probe_lone_surrogate_in_summary_returns_act_and_archives_cleanly(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "surrogate.json"
    hb.write_text(
        '{"ts": "2026-12-07T12:00:00+00:00", "status": "fail", "summary": "bad \\ud83d glyph"}',
        encoding="utf-8",
    )
    found = clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act"
    assert "\ud83d" not in found[0]["text"] and "bad ? glyph" in found[0]["text"]
    _validate_alert_schema(found[0])
    rows = [json.loads(line) for line in (probes_dir / clp.ARCHIVE_FILENAME).read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["reason"] == "probe_failed"


def test_live_probe_invalid_utf8_in_archive_does_not_crash_later_runs(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    archive = probes_dir / clp.ARCHIVE_FILENAME
    archive.write_bytes(b"\xff\xfe not-utf8\n")
    found = clp.live_probe_alerts(_probe_config(probes_dir / "missing.json"), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act"
    lines = archive.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[-1])["reason"] == "missing"


@pytest.mark.parametrize("bad_path", ["~unknownuser_gearbox_nonexistent_9999/x.json", "/tmp/probes/bad\x00path.json"])
def test_live_probe_malformed_heartbeat_path_returns_act(tmp_path, monkeypatch, bad_path):
    _probe_env(tmp_path, monkeypatch, installed=True)
    found = clp.live_probe_alerts(_probe_config(bad_path), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act"
    _validate_alert_schema(found[0])


def test_live_probe_deeply_nested_json_returns_act(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "deep.json"
    hb.write_text('{"a":' * 200000 + "1" + "}" * 200000, encoding="utf-8")
    found = clp.live_probe_alerts(_probe_config(hb), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act" and "not valid JSON" in found[0]["text"]
    _validate_alert_schema(found[0])


@pytest.mark.parametrize("bad_fix", [5, ["python3", "probe.py"]])
def test_live_probe_non_string_fix_command_normalizes_to_none_and_matches_schema(tmp_path, monkeypatch, bad_fix):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    found = clp.live_probe_alerts(_probe_config(probes_dir / "missing.json", fix_command=bad_fix), now=NOW_UTC)
    assert len(found) == 1 and found[0]["fix_command"] is None
    _validate_alert_schema(found[0])


@pytest.mark.parametrize("bad_cfg", [{"live_probes": {"name": "prod-app"}}, {"live_probes": ["not-a-dict"]}])
def test_live_probe_invalid_config_shape_emits_act_not_empty(tmp_path, monkeypatch, bad_cfg):
    _probe_env(tmp_path, monkeypatch, installed=True)
    found = clp.live_probe_alerts(bad_cfg, now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act"
    _validate_alert_schema(found[0])


@pytest.mark.parametrize("bad_max_age", ["inf", float("inf"), float("nan"), True, 0, -5])
def test_live_probe_non_finite_or_invalid_max_age_hours_emits_act(tmp_path, monkeypatch, bad_max_age):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    hb = probes_dir / "app.json"
    _write_hb(hb, {"ts": NOW_UTC.isoformat(), "status": "ok", "summary": "fresh ok"})
    found = clp.live_probe_alerts(_probe_config(hb, max_age_hours=bad_max_age), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act" and "max_age_hours" in found[0]["text"]
    _validate_alert_schema(found[0])


def test_live_probe_archive_directory_failure_warns_stderr_and_returns_alert(tmp_path, monkeypatch, capsys):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=True)
    (probes_dir / clp.ARCHIVE_FILENAME).mkdir()
    found = clp.live_probe_alerts(_probe_config(probes_dir / "missing.json"), now=NOW_UTC)
    assert len(found) == 1 and found[0]["severity"] == "act"
    assert "failed to archive alerts" in capsys.readouterr().err


def test_a_setup_with_only_some_modules_reports_no_missing_part(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ca, "CLAUDE_DIR", tmp_path)
    monkeypatch.setattr(ca, "GEARBOX", str(tmp_path / "gearbox"))
    monkeypatch.setattr(ca, "brain_alerts", lambda: [])
    sources = {"routing-cadence", "gearbox-drift", "govrun", "collector"}
    full = ca.collect({"snapshot": {"plans": []}})
    assert {a["source"] for a in full["alerts"]} == sources  # a missing part of a full setup is a fault
    assert ca.collect({"modules_only": True, "snapshot": {"plans": []}})["alerts"] == []

    # The queue is there and its optional hook is not. A blocked slot still counts.
    monkeypatch.setattr(ca, "govrun_alerts", lambda: [
        ca.alert("govrun", "act", "job governor enforcement is DISARMED (no hook file - nothing enforces the budget)"),
        ca.alert("govrun", "act", "govrun slot s1 is blocked: HELD")])
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "govrun.py").write_text("")
    part = ca.collect({"modules_only": True, "snapshot": {"plans": []}})
    assert [a["text"] for a in part["alerts"]] == ["govrun slot s1 is blocked: HELD"]
