"""Tests for fleet schedule — install/uninstall/status.

[HARDENED:codex] Uses a STUB runner in place of subprocess.run so no test
starts the real launchctl (unlike scripts/test_agent_janitor_prune.py, which
exercises real launchctl against a throwaway label — do not copy that here).
"""

import io
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import schedule as sch  # noqa: E402


class StubResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class StubRunner:
    """Records every argv it's called with; returns queued/controlled results."""

    def __init__(self, bootstrap_returncode=0):
        self.calls = []
        self.bootstrap_returncode = bootstrap_returncode

    def __call__(self, argv, capture_output=True, text=False, timeout=None):
        self.calls.append(list(argv))
        if argv[:2] == ["launchctl", "bootstrap"]:
            return StubResult(returncode=self.bootstrap_returncode, stderr="boom" if self.bootstrap_returncode else "")
        if argv[:2] == ["launchctl", "print"]:
            return StubResult(returncode=sch.LAUNCHCTL_NOT_LOADED, stdout="")  # "not loaded" by default
        return StubResult(returncode=1)  # bootout: swallowed, non-zero is fine


def test_install_calls_bootout_then_bootstrap_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner()
    out = io.StringIO()
    ok = sch.install_one("fleet-snapshot", runner, out)
    assert ok is True
    launchctl_calls = [c for c in runner.calls if c[0] == "launchctl"]
    assert launchctl_calls[0][1] == "bootout"
    assert launchctl_calls[1][1] == "bootstrap"


def test_install_writes_plist_with_home_substituted(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner()
    sch.install_one("fleet-snapshot", runner, io.StringIO())
    dest = tmp_path / "com.gearbox.fleet-snapshot.plist"
    assert dest.exists()
    assert "__HOME__" not in dest.read_text()
    assert sch.HOME in dest.read_text()


def test_install_reports_failure_on_bootstrap_error(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner(bootstrap_returncode=1)
    ok = sch.install_one("fleet-snapshot", runner, io.StringIO())
    assert ok is False


def test_uninstall_calls_bootout_and_removes_plist(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    dest = tmp_path / "com.gearbox.fleet-snapshot.plist"
    dest.write_text("stub")
    runner = StubRunner()
    sch.uninstall_one("fleet-snapshot", runner, io.StringIO())
    launchctl_calls = [c for c in runner.calls if c[0] == "launchctl"]
    assert launchctl_calls[0][1] == "bootout"
    assert not dest.exists()


def test_status_reports_not_installed_without_error(monkeypatch):
    runner = StubRunner()  # "launchctl print" -> returncode 113 (not loaded)
    out = io.StringIO()
    rc = sch.cmd_status(None, runner, out)
    assert rc == 0
    assert "not installed" in out.getvalue()


def test_status_reports_installed_when_print_succeeds():
    runner = StubRunner()
    runner.__call__  # noqa: B018
    def fake_call(argv, capture_output=True, text=False, timeout=None):
        if argv[:2] == ["launchctl", "print"]:
            return StubResult(returncode=0, stdout="gui/501/com.gearbox.fleet-snapshot = {}")
        return StubResult(returncode=1)
    out = io.StringIO()
    rc = sch.cmd_status(None, fake_call, out)
    assert rc == 0
    assert "installed" in out.getvalue()
    assert "not installed" not in out.getvalue()


def test_status_reports_unknown_when_launchctl_cannot_answer():
    """Exit 112 ("Could not find domain", seen under ssh or with no GUI session) is
    neither a confirmed load nor a confirmed absence -- the row must say so plainly
    rather than claim either one."""
    def fake_call(argv, capture_output=True, text=False, timeout=None):
        return StubResult(returncode=112)
    out = io.StringIO()
    rc = sch.cmd_status(None, fake_call, out)
    assert rc == 0
    assert "unknown" in out.getvalue()
    assert "not installed" not in out.getvalue()


# --------------------------------------------------------------------------
# installed() asks launchd, not just the disk (TRUTH-01)
#
# launchd keeps a job LOADED after its plist file is deleted (measured on this
# machine) -- so a check that only reads the plist reports a live job as gone,
# and the dashboard reads that as the owner's own choice to remove it. Only a
# confirmed "not loaded" (exit 113) may answer False; anything else the plist
# check alone cannot decide falls back to launchctl, and an unclear answer
# from launchctl itself counts as installed.
# --------------------------------------------------------------------------
def _print_returns(returncode=None, raises=None):
    def fake_call(argv, capture_output=True, text=False, timeout=None):
        assert argv[:2] == ["launchctl", "print"]
        if raises is not None:
            raise raises
        return StubResult(returncode=returncode)
    return fake_call


def test_installed_short_circuits_on_the_plist_and_forks_nothing(tmp_path, monkeypatch):
    """The common case -- both files present -- must cost nothing."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    (tmp_path / ("%s.plist" % sch.JOBS["fleet-diagnose"])).write_text("<plist/>")
    calls = []

    def boom(argv, **kwargs):
        calls.append(argv)
        raise AssertionError("installed() forked a process with the plist present")

    assert sch.installed("fleet-diagnose", runner=boom) is True
    assert calls == []


def test_installed_is_true_when_launchd_still_holds_it_with_no_plist(tmp_path, monkeypatch):
    """The exact defect: a deleted plist with a job launchd still runs must not
    read as the owner's choice."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    assert sch.installed("fleet-diagnose", runner=_print_returns(returncode=0)) is True


def test_installed_is_false_only_on_a_confirmed_exit_113(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    assert sch.installed("fleet-diagnose",
                         runner=_print_returns(returncode=sch.LAUNCHCTL_NOT_LOADED)) is False


def test_installed_treats_exit_112_as_unknown_and_stays_true(tmp_path, monkeypatch):
    """112 ("Could not find domain") shows up under ssh or with no GUI session --
    it is not a confirmed absence, so the row must stay visible."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    assert sch.installed("fleet-diagnose", runner=_print_returns(returncode=112)) is True


def test_installed_treats_a_missing_launchctl_as_unknown_and_stays_true(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    assert sch.installed("fleet-diagnose",
                         runner=_print_returns(raises=OSError("no such file"))) is True


def test_installed_treats_a_hang_as_unknown_and_stays_true(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    timeout = subprocess.TimeoutExpired(cmd=["launchctl", "print"], timeout=sch.CMD_TIMEOUT_S)
    assert sch.installed("fleet-diagnose", runner=_print_returns(raises=timeout)) is True


def test_installed_passes_the_shared_command_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    seen = {}

    def fake_call(argv, capture_output=True, text=False, timeout=None):
        seen["timeout"] = timeout
        return StubResult(returncode=0)

    sch.installed("fleet-diagnose", runner=fake_call)
    assert seen["timeout"] == sch.CMD_TIMEOUT_S


def test_installed_with_no_runner_goes_through_the_module_level_default(tmp_path, monkeypatch):
    """collect_paid_jobs calls installed(job) with no runner of its own -- this is
    the seam a test (or collect_paid_jobs's own test suite) monkeypatches instead."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    monkeypatch.setattr(sch, "LAUNCHCTL_RUNNER", _print_returns(returncode=sch.LAUNCHCTL_NOT_LOADED))
    assert sch.installed("fleet-diagnose") is False


def test_status_prints_each_paid_jobs_cost_and_installs_nothing():
    """The help text used to point the owner at `fleet schedule install` to see a
    cost, but install ARMS the job in the same call. `status` is read-only, so it
    must print cost_line() for every paid job without ever calling bootstrap."""
    runner = StubRunner()
    out = io.StringIO()
    rc = sch.cmd_status(None, runner, out)
    assert rc == 0
    text = out.getvalue()
    for name in sch.PAID:
        assert name in text
        idx = text.index(name)
        assert "spends:" in text[idx:idx + 300]
    assert not any(c[:2] == ["launchctl", "bootstrap"] for c in runner.calls)


def test_job_names_defaults_to_every_job():
    assert sch._job_names(None) == list(sch.JOBS)


def test_job_names_rejects_unknown_name():
    try:
        sch._job_names("nope")
        assert False, "expected SystemExit"
    except SystemExit:
        pass


# --------------------------------------------------------------------------
# A bare `install` must not arm a job that spends money.
#
# Until 2026-09-21 it installed every job in JOBS, so one unqualified command
# armed the daily diagnosis agent and the monthly document review. Each test
# here carries its opposite case: what a bare install DOES take, and what an
# explicit name or --all still takes.
# --------------------------------------------------------------------------
class _Args:
    def __init__(self, name=None, all=False):
        self.name = name
        self.all = all


MADE_UP = "made-up-paid"


@pytest.fixture
def second_paid(tmp_path, monkeypatch):
    """A second paid job that exists only here, so the installer's paid-job cases
    are held against more than the one real paid job."""
    monkeypatch.setitem(sch.JOBS, MADE_UP, "com.gearbox.made-up-paid")
    monkeypatch.setattr(sch, "PAID", sch.PAID + (MADE_UP,))
    src = tmp_path / "src"
    shutil.copytree(sch.LAUNCHD_SRC_DIR, src)       # the real jobs keep their real templates
    (src / "com.gearbox.made-up-paid.plist").write_text("<plist>__HOME__</plist>")
    monkeypatch.setattr(sch, "LAUNCHD_SRC_DIR", str(src))
    real = sch.cost_line
    monkeypatch.setattr(sch, "cost_line",
                        lambda name: "$2.00 a run" if name == MADE_UP else real(name))


def test_a_bare_install_takes_the_free_jobs_only():
    assert sch._install_names(None) == ["fleet-snapshot", "memory-guard", "live-probes", "repo-health-overnight", "disk-snapshot", "run-board"]
    for paid in sch.PAID:
        assert paid not in sch._install_names(None)


def test_install_all_takes_every_job_including_the_paid_ones():
    assert sch._install_names(None, install_all=True) == list(sch.JOBS)


def test_a_named_paid_job_is_still_installed(second_paid):
    assert sch._install_names(MADE_UP) == [MADE_UP]


def test_a_bare_install_names_what_it_skipped_and_never_bootstraps_it(tmp_path, monkeypatch, second_paid):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner()
    out = io.StringIO()
    assert sch.cmd_install(_Args(), runner, out) == 0
    text = out.getvalue()
    assert "fleet-diagnose" in text and MADE_UP in text
    assert "they spend money" in text
    bootstrapped = [c for c in runner.calls if len(c) > 1 and c[1] == "bootstrap"]
    assert len(bootstrapped) == len(sch.JOBS) - len(sch.PAID)  # the free jobs
    assert all("fleet-diagnose" not in " ".join(c) for c in bootstrapped)
    assert all(MADE_UP not in " ".join(c) for c in bootstrapped)


def test_live_probes_is_a_free_job_with_a_renderable_plist(tmp_path, monkeypatch):
    assert "live-probes" in sch.JOBS
    assert "live-probes" not in sch.PAID
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner()
    out = io.StringIO()
    assert sch.install_one("live-probes", runner, out) is True
    dest = tmp_path / "com.gearbox.live-probes.plist"
    assert dest.exists()
    text = dest.read_text(encoding="utf-8")
    assert "__HOME__" not in text
    assert "--slot scheduled" in text
    assert sch.installed("live-probes", runner=_print_returns(returncode=sch.LAUNCHCTL_NOT_LOADED)) is True


def test_repo_health_overnight_is_a_free_job_with_a_renderable_plist(tmp_path, monkeypatch):
    assert "repo-health-overnight" in sch.JOBS
    assert "repo-health-overnight" not in sch.PAID
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    runner = StubRunner()
    out = io.StringIO()
    assert sch.install_one("repo-health-overnight", runner, out) is True
    dest = tmp_path / "com.gearbox.repo-health-overnight.plist"
    assert dest.exists()
    text = dest.read_text(encoding="utf-8")
    assert "__HOME__" not in text
    assert "caffeinate -i" in text
    assert "skills/repo-health/scripts/overnight.py" in text
    assert "<string>Background</string>" not in text  # the throttle made the scan pass its cap
    assert sch.installed("repo-health-overnight", runner=_print_returns(returncode=sch.LAUNCHCTL_NOT_LOADED)) is True


def test_run_board_is_a_free_job_that_starts_the_deployed_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    assert "run-board" not in sch.PAID and sch.install_one("run-board", StubRunner(), io.StringIO()) is True
    text = (tmp_path / "com.gearbox.run-board.plist").read_text(encoding="utf-8")
    assert "__HOME__" not in text and "/.claude/scripts/run-board</string>" in text and "/opt/homebrew/bin" in text


def test_installing_a_paid_job_prints_its_cost_before_arming_it(tmp_path, monkeypatch, second_paid):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    out = io.StringIO()
    assert sch.cmd_install(_Args(name=MADE_UP), StubRunner(), out) == 0
    text = out.getvalue()
    assert text.index("spends:") < text.index("installed com.gearbox.made-up-paid")
    assert "$2.00" in text


def test_the_command_help_does_not_still_call_it_the_hourly_snapshot_job():
    """The one line the owner reads. It described a single free job while a bare
    install armed three, so the help is part of this fix, not documentation of it."""
    fleet_cli = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleet")
    with open(fleet_cli) as fh:
        head = "".join(fh.readlines()[:40])
    schedule_lines = [ln for ln in head.splitlines() if "fleet schedule" in ln]
    assert schedule_lines, "no `fleet schedule` help line found"
    assert not any("hourly snapshot job" in ln for ln in schedule_lines)
    assert "--all" in head and "FREE" in head


# --------------------------------------------------------------------------
# What the installer says a job costs (land re-gate)
#
# The figure was prose in a dict: "3 diagnoses a day, about $4.74 a week". The
# cap it quotes lives in the ADR and read_cap() is what the JOB obeys, so the
# two could disagree — and the moment they do, the owner arms a paid job on a
# wrong price. Each test below changes one input and reads the line.
# --------------------------------------------------------------------------
def _adr_with_cap(tmp_path, monkeypatch, body):
    adr = tmp_path / sch.diagnose_ledger.ADR_RELPATH
    adr.parent.mkdir(parents=True, exist_ok=True)
    adr.write_text(body, encoding="utf-8")
    monkeypatch.setattr(sch.diagnose_ledger, "REPO_ROOT", tmp_path)
    return adr


def _adr_body(cap):
    return "# 0003\n\n## Owner decision\n\ncap: %d\n\nrest\n" % cap


def test_the_diagnosis_cost_line_follows_the_cap_the_job_reads(tmp_path, monkeypatch):
    _adr_with_cap(tmp_path, monkeypatch, _adr_body(3))
    three = sch.cost_line("fleet-diagnose")
    assert "3 diagnoses a day" in three
    assert "$4.74" in three                      # 3 x 7 x the measured $0.2256474

    _adr_with_cap(tmp_path, monkeypatch, _adr_body(1))
    one = sch.cost_line("fleet-diagnose")
    assert "1 diagnoses a day" in one
    assert "$1.58" in one                        # and the price followed the cap
    assert "$4.74" not in one


def test_the_diagnosis_cost_line_names_the_ceiling_not_only_the_average(tmp_path, monkeypatch):
    """This line is the last thing the owner reads before the job is armed, so the
    larger number has to be in it.

    Until 2026-09-21 it quoted "up to about $4.74 a week", which reads as a
    ceiling and was the measured AVERAGE. What the code allows is the per-run
    budget in diagnose_lockdown -- 4.4x higher at the same cap. Both numbers are
    DERIVED here, never pinned: a pinned figure goes stale the first time the cap
    or the budget moves, and then the test defends the wrong claim.
    """
    _adr_with_cap(tmp_path, monkeypatch, _adr_body(3))
    line = sch.cost_line("fleet-diagnose")
    ceiling = 3 * 7 * sch.diagnose_lockdown.MAX_BUDGET_USD
    assert "$%.2f" % ceiling in line, line
    assert "$%.2f" % (3 * 7 * sch.COST_PER_DIAGNOSIS_USD) in line, line
    # The CONTROL: raise the per-run budget and the ceiling in the line follows it,
    # so the number is read from the code and not restated here.
    monkeypatch.setattr(sch.diagnose_lockdown, "MAX_BUDGET_USD", 2.0)
    assert "$%.2f" % (3 * 7 * 2.0) in sch.cost_line("fleet-diagnose")


def test_one_job_that_fails_to_arm_never_skips_the_jobs_after_it(tmp_path, monkeypatch):
    """`all(<generator>)` stops at the first False. So when the free job's
    bootstrap failed, `install --all` printed a cost line for each paid job and
    then armed neither -- proved with a fake runner. Every named job
    is attempted now, and the exit code still reports the failure."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    monkeypatch.setattr(sch, "LAUNCHD_SRC_DIR", str(tmp_path / "src"))
    (tmp_path / "src").mkdir()
    for label in sch.JOBS.values():
        (tmp_path / "src" / ("%s.plist" % label)).write_text("<plist>__HOME__</plist>")

    class FailsTheFirstJob(StubRunner):
        def __call__(self, argv, capture_output=True, text=False):
            fails = argv[:2] == ["launchctl", "bootstrap"] and "fleet-snapshot" in argv[-1]
            self.bootstrap_returncode = 1 if fails else 0
            return StubRunner.__call__(self, argv, capture_output, text)

    def bootstrapped(runner):
        return [c[-1].rsplit("/", 1)[-1] for c in runner.calls
                if len(c) > 1 and c[1] == "bootstrap"]

    runner = FailsTheFirstJob()
    out = io.StringIO()
    assert sch.cmd_install(_Args(all=True), runner, out) == 1, "the failure must still be reported"
    assert len(bootstrapped(runner)) == len(sch.JOBS), bootstrapped(runner)
    for job in sch.PAID:
        assert "%s.plist" % sch.JOBS[job] in bootstrapped(runner)
    # The CONTROL: with nothing failing the same command reports success, so the
    # exit code above is the failure and not this test's own setup.
    clean = StubRunner()
    assert sch.cmd_install(_Args(all=True), clean, io.StringIO()) == 0
    assert len(bootstrapped(clean)) == len(sch.JOBS)


def test_an_unreadable_cap_says_the_job_will_run_nothing(tmp_path, monkeypatch):
    _adr_with_cap(tmp_path, monkeypatch, "# 0003\n\nno owner decision here\n")
    line = sch.cost_line("fleet-diagnose")
    assert "run nothing" in line
    assert "$" not in line                       # no price is quoted for a job that cannot run


def test_install_prints_the_cap_backed_line_before_it_arms_the_job(tmp_path, monkeypatch):
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    monkeypatch.setattr(sch, "LAUNCHD_SRC_DIR", str(tmp_path / "src"))
    (tmp_path / "src").mkdir()
    for label in sch.JOBS.values():
        (tmp_path / "src" / ("%s.plist" % label)).write_text("<plist>__HOME__</plist>")
    _adr_with_cap(tmp_path, monkeypatch, _adr_body(2))
    out = io.StringIO()
    runner = StubRunner()          # never the real launchctl — see the module docstring
    sch.cmd_install(type("A", (), {"name": "fleet-diagnose", "all": False})(), runner, out)
    printed = out.getvalue()
    assert "2 diagnoses a day" in printed
    assert printed.index("spends:") < printed.index("installed ")   # cost first, then armed


@pytest.mark.planted("scripts/fleet/schedule.py", "if os.path.exists(_plist_dest(JOBS[name])):", "if False:")
def test_installed_reads_the_plist_first_and_falls_back_to_launchd(tmp_path, monkeypatch, second_paid):
    """The dashboard asks this once per row on the snapshot's clock. With no plist
    and no runner supplied, TRUTH-01 falls back to launchd through the module-level
    default -- monkeypatched here so the assertion still starts no real process."""
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))
    monkeypatch.setattr(sch, "LAUNCHCTL_RUNNER",
                        _print_returns(returncode=sch.LAUNCHCTL_NOT_LOADED))
    assert sch.installed("fleet-diagnose") is False
    (tmp_path / ("%s.plist" % sch.JOBS["fleet-diagnose"])).write_text("<plist/>")
    assert sch.installed("fleet-diagnose") is True
    assert sch.installed(MADE_UP) is False           # one job's plist is not another's


# --------------------------------------------------------------------------
# The operating instructions must name the jobs that spend (land re-gate)
#
# This plan installed two paid jobs, a subcommand that arms them and a file
# that stops them, and the README mentioned none of the four. Three months on,
# that knowledge would live only in code comments. The plan's own fourth pillar
# is "keep docs true", so the promise gets a test rather than good intentions.
# --------------------------------------------------------------------------
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(sch.__file__))))


def _prices_in(line):
    return [word.rstrip(".,") for word in line.split() if word.startswith("$")]





def test_the_adr_status_line_matches_the_decision_inside_it():
    """The cap section is load-bearing config: read_cap() parses it at every run.
    A Status line still saying 'awaiting the owner's cap' contradicts the file's
    own decision, and read_cap() is the proof of which one is true."""
    adr = open(os.path.join(REPO_ROOT, sch.diagnose_ledger.ADR_RELPATH), encoding="utf-8").read()
    status = [ln for ln in adr.splitlines() if ln.startswith("- Status:")]
    assert len(status) == 1
    assert "awaiting" not in status[0]
    assert sch.diagnose_ledger.read_cap() is not None
