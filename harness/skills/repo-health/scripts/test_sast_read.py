"""A scanner result that was read once does not fail the check again before its end date."""
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import sast_scan  # noqa: E402
from test_sast_scan import _commit, _fake_semgrep, _make_repo  # noqa: E402

TODAY = date(2026, 12, 29)
CODE = "def f(sql):\n    run(sql)\n"


@pytest.fixture()
def scan(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path)

    def go(code, *lines, severity="ERROR", today=TODAY, full=True):
        if (repo / "app.py").read_text() != code:
            _commit(repo, "app.py", code, "c")
        results = [{"check_id": "raw-sql", "path": "app.py", "start": {"line": n, "col": 1},
                    "end": {"line": n}, "extra": {"severity": severity, "lines": "requires login"}}
                   for n in lines]
        script, _ = _fake_semgrep(tmp_path, results=results)
        monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))
        capsys.readouterr()
        sast_scan.record(repo, full=full, today=today)
        return json.loads(capsys.readouterr().out)
    return repo, go


def _store(repo, *keys, expires="2027-03-29", **more):
    path = repo / ".claude" / "health" / "accepted-risks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{
        "id": k, "package": "", "kind": "sast", "reason": "constant text", "ruling": "read",
        "accepted_on": "2026-12-29", "review_by": expires, "expires": expires,
        "fix_available": False, "accept_despite_fix": False, **more} for k in keys]))


def _keys(repo):
    return [f["key"] for f in sast_scan.read_open_findings(repo)]


def test_a_read_result_passes_until_its_end_date_and_survives_a_line_move(scan):
    repo, run_scan = scan
    assert run_scan(CODE, 2)["status"] == "fail"
    _store(repo, *_keys(repo))
    out = run_scan(CODE, 2)
    assert out["status"] == "pass" and "1 read before" in out["detail"]
    assert run_scan("y = 0\n" + CODE, 3)["status"] == "pass"
    assert run_scan("y = 0\n" + CODE, 3, today=date(2027, 3, 30))["status"] == "fail"


def test_a_changed_line_and_a_second_equal_line_count_again(scan):
    repo, run_scan = scan
    twice = CODE + "    run(sql)\n"
    run_scan(twice, 2, 3)
    first, second = _keys(repo)
    assert first == second
    _store(repo, first)
    out = run_scan(twice, 2, 3)
    assert out["status"] == "fail" and out["detail"].startswith("1 open")
    _store(repo, first, second)
    assert run_scan(twice, 2, 3)["status"] == "pass"
    assert run_scan(twice.replace("sql)", "sql + name)"), 2, 3)["status"] == "fail"


def test_a_weekly_scan_reads_the_same_answers(scan):
    repo, run_scan = scan
    run_scan(CODE, 2)
    _store(repo, *_keys(repo))
    assert run_scan(CODE, full=False)["status"] == "pass"
    assert run_scan(CODE + "run(sql)\n", 3, full=False)["status"] == "fail"


def test_a_line_changed_in_place_counts_in_the_weekly_scan(scan):
    repo, run_scan = scan
    run_scan(CODE, 2)
    _store(repo, *_keys(repo))
    out = run_scan(CODE.replace("(sql)\n", "(sql + name)\n"), 2, full=False)
    assert out["status"] == "fail" and out["new"] == 1


def test_a_change_of_the_function_around_counts_and_a_change_elsewhere_does_not(scan):
    repo, run_scan = scan
    code = "def a():\n    sql = 'x'\n    run(sql)\n"
    run_scan(code, 3)
    _store(repo, *_keys(repo))
    assert run_scan("import os\n\n" + code + "\n\ndef b():\n    pass\n", 5)["status"] == "pass"
    assert run_scan(code.replace("'x'", "input()"), 3)["status"] == "fail"
    assert run_scan(code.replace("def a", "def c"), 3)["status"] == "fail"


GUARDED = "@login\ndef a(q):\n    if ok(q):\n        run(q)\n"


@pytest.mark.parametrize("changed,line", [
    (GUARDED.replace("ok(q)", "True"), 4),                          # the guard
    (GUARDED.replace("@login\n", "\n"), 4),                         # the decorator
    (GUARDED.replace("        run", "    run"), 4),                 # out of the guard
    (GUARDED.replace("ok(q):", "ok(q):\r        pass"), 4),         # another line count
])
def test_a_weekly_scan_that_reports_nothing_sees_the_change_around(scan, changed, line):
    repo, run_scan = scan
    run_scan(GUARDED, line)
    _store(repo, *_keys(repo))
    assert run_scan("import os\n" + GUARDED, full=False)["status"] == "pass"
    assert run_scan(changed, full=False)["status"] == "fail"


def test_a_change_of_the_outer_function_counts_and_no_file_stops_the_scan(scan):
    repo, run_scan = scan
    code = "def a(q):\n    q = clean(q)\n    def b():\n        run(q)\n    return b\n"
    run_scan(code, 4)
    _store(repo, *_keys(repo))
    assert run_scan(code.replace("clean(q)", "q"), 4)["status"] == "fail"
    assert run_scan("x = " + "(" * 5000 + "\nrun(q)\n", 2)["status"] == "fail"


def test_a_broken_row_is_named_and_an_old_finding_without_a_key_counts(scan):
    repo, run_scan = scan
    run_scan(CODE, 2)
    _store(repo, *_keys(repo), extra="x")
    out = run_scan(CODE, 2)
    assert out["status"] == "fail" and "schema mismatch" in out["detail"]
    _store(repo, *_keys(repo))
    found = sast_scan.read_open_findings(repo)
    del found[0]["key"]
    sast_scan.write_open_findings(repo, found)
    assert run_scan(CODE, full=False)["status"] == "fail"
