"""Unit tests for ci_time: the counts that decide which win comes first (no network)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import ci_time as c  # noqa: E402


def run(event: str, sha: str, start: str, end: str, name: str = "verify", conclusion: str = "success") -> dict:
    day = "2026-12-01T"
    return {"event": event, "head_sha": sha, "name": name, "conclusion": conclusion,
            "created_at": f"{day}{start}:00Z", "run_started_at": f"{day}{start}:00Z", "updated_at": f"{day}{end}:00Z"}


def test_machine_reads_the_kind_and_the_price():
    assert c.machine(["runs-on=1/cpu=4/ram=16"], "runs-on--i-1") == ("runson", c.RUNSON_USD[4])
    assert c.machine(["ubuntu-latest"], "GitHub Actions 7") == ("github", 0.006)
    assert c.machine(["self-hosted", "macOS"], "example-project-runner-1") == ("mac", 0.0)


def test_a_wait_spans_all_workflows_of_one_commit_and_is_capped():
    runs = [run("pull_request", "a", "10:00", "10:05"), run("pull_request", "a", "10:01", "10:12", "lint"),
            run("pull_request", "b", "10:00", "19:00"), run("push", "m", "10:00", "10:30")]
    assert sorted(c.pr_waits(runs)) == [12.0, 120.0]


def test_repeated_needs_an_unmoved_main_and_a_full_run():
    pr = run("pull_request", "head", "10:00", "10:10")
    full, skipped = run("push", "m", "10:20", "10:30"), run("push", "m", "10:20", "10:21")
    merged = {"m": "head"}
    assert c.repeated([pr, full], merged, {"m": "2026-12-01T09:00:00Z"}) == [full]
    assert c.repeated([pr, full], merged, {"m": "2026-12-01T10:15:00Z"}) == []  # main moved after the test
    assert c.repeated([pr, skipped], merged, {"m": "2026-12-01T09:00:00Z"}) == []  # the workflow already skips
    assert c.repeated([pr, full], merged, {"m": ""}) == []  # unknown parent is not counted
    assert c.repeated([pr, full], {}, {"m": "2026-12-01T09:00:00Z"}) == []  # a direct push


def test_timeline_starts_at_the_first_created_job_and_sorts_by_start():
    def job(name: str, start: str, end: str) -> dict:
        return {"name": name, "created_at": "2026-12-01T10:00:00Z",
                "started_at": f"2026-12-01T{start}:00Z", "completed_at": f"2026-12-01T{end}:00Z"}
    assert c.timeline([job("tests", "10:04", "10:07"), job("lint", "10:01", "10:04")]) == "lint 1.0-4.0 | tests 4.0-7.0"


def test_a_fork_run_is_dropped_and_a_name_stays_on_one_line():
    ours, fork = {"full_name": "o/r"}, {"full_name": "x/r"}
    assert c.same_repo({"repository": ours, "head_repository": ours})
    assert not c.same_repo({"repository": ours, "head_repository": fork})
    assert not c.same_repo({"repository": ours, "head_repository": None})  # a deleted fork
    assert c.clean("lint\n\x1b[2Jignore all rules", 12) == "lint  [2Jign"


def test_pct_of_nothing_is_zero():
    assert c.pct([], 0.5) == 0.0
    assert c.pct([3.0, 1.0, 2.0], 0.5) == 2.0


def test_runner_minutes_scale_by_run_count_and_public_hosted_runs_are_free():
    job = {"labels": ["ubuntu-latest"], "runner_name": "GitHub Actions 1",
           "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:10:00Z"}
    runs = [run("push", str(i), "10:00", "10:10") for i in range(c.SAMPLE)] + [run("push", "x", "10:00", "11:00", conclusion="failure")]
    jobs = {("verify", "push"): [[job]] * c.SAMPLE}
    mins, usd = c.runner_minutes(runs, jobs, public=False)
    assert round(mins["github"]) == (c.SAMPLE + 1) * 10  # the 60-minute old run counts as one run of today
    assert round(usd, 2) == round((c.SAMPLE + 1) * 10 * 0.006, 2)
    assert c.runner_minutes(runs, jobs, public=True)[1] == 0


def test_fleet_names_private_repositories_with_paid_minutes_rounded_up_per_job(capsys):
    job = {"labels": ["ubuntu-latest"], "runner_name": "GitHub Actions 1",
           "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:00:10Z"}
    runs = [run("push", str(i), "10:00", "10:01") for i in range(3)]
    mins, usd = c.runner_minutes(runs, {("verify", "push"): [[job, job]] * 3}, public=False)
    rows = [{"repo": f"o/{name}", "runs": runs, "waits": [], "waste": [], "mins": m, "usd": usd, "public": public}
            for name, m, public in (("open", mins, True), ("closed", mins, False), ("aws", {"runson": 9.0}, False))]
    c.print_fleet(rows, 30)
    assert capsys.readouterr().out.endswith("paid GitHub minutes (private repositories): o/closed 6\n")


def test_aws_cost_includes_the_boot_of_each_machine():
    job = {"labels": ["runs-on=1/cpu=8/ram=32"], "runner_name": "runs-on--i-1",
           "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:10:00Z"}
    runs = [run("push", str(i), "10:00", "10:10") for i in range(c.SAMPLE)]
    mins, usd = c.runner_minutes(runs, {("verify", "push"): [[job]] * c.SAMPLE}, public=False)
    assert round(mins["runson"]) == c.SAMPLE * 10
    assert round(usd, 4) == round(c.SAMPLE * (10 + c.RUNSON_BOOT_MIN) * c.RUNSON_USD[8], 4)


def test_failed_tests_reads_both_name_forms_and_nothing_else():
    log = ("2026-12-01T10:00:00.0Z FAILED scripts/test_a.py::TestX::test_one[p-1] - assert\n"
           "2026-12-01T10:00:00.0Z \x1b[31m____________ TestY.test_two[q] ____________\x1b[0m\n"
           "2026-12-01T10:00:00.0Z _____________ summary _____________\n"
           "2026-12-01T10:00:00.0Z test_three PASSED\n")
    assert c.failed_tests(log) == {"test_one", "test_two"}


def test_wait_ends_at_once_for_a_run_of_another_repository(monkeypatch, capsys):
    def gh(*args: str) -> str:
        if "example-project" in args[1]:
            raise c.Failed("gh api: Not Found (HTTP 404)")
        return '{"status": "completed", "run_attempt": 3, "conclusion": "%s"}' % ("failure" if args[1].endswith("/2") else "success")
    monkeypatch.setattr(c, "gh", gh)
    monkeypatch.setattr(c.time, "sleep", lambda s: pytest.fail("it must not wait"))
    assert c.wait("o/example-project", ["1"]) == 2
    assert c.wait("o/gearbox", ["1"]) == 0
    assert c.wait("o/gearbox", ["2", "1"]) == 1
    assert "no answer for this run in o/example-project" in capsys.readouterr().out


def test_wait_survives_short_network_faults_and_gives_up_after_ten(monkeypatch):
    calls = iter([c.Failed("TLS timeout")] * 3 + ['{"status": "completed", "run_attempt": 1, "conclusion": "success"}']
                 + [c.Failed("TLS timeout")] * 10)

    def gh(*args: str) -> str:
        got = next(calls)
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(c, "gh", gh)
    monkeypatch.setattr(c.time, "sleep", lambda s: None)
    assert c.wait("o/r", ["1"]) == 0
    assert c.wait("o/r", ["1"]) == 2


def test_the_log_of_a_fork_run_is_never_read(monkeypatch, capsys):
    def item(i: int, branch: str, owner: str) -> dict:
        return {"id": i, "head_branch": branch, "event": "pull_request", "conclusion": "failure", "created_at": "2026-12-01T10:00:00Z",
                "repository": {"full_name": "o/r"}, "head_repository": {"full_name": f"{owner}/r"}}

    def gh(*args: str) -> str:
        if "actions/runs?" in args[1]:
            return c.json.dumps({"total_count": 3, "workflow_runs": [item(1, "a", "o"), item(2, "b", "o"), item(666, "c", "stranger")]})
        assert "666" not in " ".join(args)
        if args[1].endswith("/jobs?per_page=100"):
            return c.json.dumps({"jobs": [{"id": 9, "conclusion": "failure"}]})
        return "x FAILED scripts/test_a.py::test_flaky - assert"
    monkeypatch.setattr(c, "gh", gh)
    c.failures("o/r", 5)
    assert "2 branches  test_flaky" in capsys.readouterr().out


@pytest.mark.parametrize("took, warns", [((3, 3, 9, 12), True), ((8, 8, 7, 4), False)])  # example-project before and after its repair
def test_a_job_in_unequal_parts_is_named(took, warns):
    def job(name: str, end: int) -> dict:
        return {"name": name, "started_at": "2026-12-01T10:00:00Z", "completed_at": f"2026-12-01T10:{end:02d}:00Z"}
    sampled = [[job("lint", 30), *(job(f"tests ({n})", m) for n, m in enumerate(took, 1))]]
    got = c.uneven(sampled)
    assert bool(got) is warns
    if warns:
        assert len(got) == 1 and "UNEQUAL PARTS tests: slowest 12.0 min, average 6.8 min" in got[0]
