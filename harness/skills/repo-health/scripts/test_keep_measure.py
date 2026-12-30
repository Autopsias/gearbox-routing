"""keep.py measure on recorded answers: no network, no real record, and a failed read is never a good number."""
import json
from datetime import date, datetime, timedelta, timezone

import keep
import keep_log
import keep_look
import keep_measure
import keep_repos
import pytest
from test_keep_look import ENTRY, HEAD, OLD, Fake, pull, run_row

KM = "skills/repo-health/scripts/keep_measure.py"
RED, OLD_GREEN, APART, BACK, MERGED, ALERTS = (
    "Main red", "Green update requests older than 14 days in repos with mode",
    "Green update requests older than 14 days in repos without", "Repairs taken back", "Merged repairs", "Open critical")
SINCE = date(2026, 12, 27)
MERGE = {**ENTRY, "mode": "merge"}


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


def runs(*rows):
    """The runs as GitHub gives them: `created` in the address limits the days."""
    def answer(url):
        found = [r for r in rows if "created=" not in url or r["created_at"] >= f"{ago(7)}T00:00:00Z"]
        return {"total_count": len(found), "workflow_runs": found}
    return answer


def red_for(days):
    return runs(run_row("failure", ago(0)), run_row("failure", ago(days)), run_row("success", ago(days + 1), OLD))


def alert(number=7, level="high", repair="2.0", ghsa="GHSA-aaaa-bbbb-cccc"):
    return {"number": number, "security_advisory": {"severity": level, "ghsa_id": ghsa, "cve_id": "CVE-2026-1"},
            "dependency": {"package": {"name": "thing"}},
            "security_vulnerability": {"first_patched_version": repair and {"identifier": repair}}}


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")
    monkeypatch.setenv("FOLLOWUP_LEDGER", str(tmp_path / "ledger.json"))
    keep_log.append("run_start", run="r1", take_over=False)
    return tmp_path


def book(folder, key, status="needs-you", result="", day=None):
    (folder / "ledger.json").write_text(json.dumps([
        {"id": "a1", "key": key, "status": status, "result": result, "created": f"{day or ago(0)}T06:00:00",
         "due": ago(0)}]))


def report(fake=None, entries=(MERGE,), since=SINCE):
    return keep_measure.measure({"repos": list(entries)}, since, keep_look.Reader(fake or Fake(), pause=0))


def number(text, title):
    (line,) = [line for line in text.split("\n") if line.startswith(title)]
    return line.split(": ", 1)[1]


@pytest.mark.planted(KM, "return str(len(self.found))", 'return "0?"')
def test_all_good_is_zero():
    text = report()
    assert [number(text, t) for t in (RED, OLD_GREEN, APART, BACK, MERGED, ALERTS)] == ["0"] * 6


@pytest.mark.planted(KM, "        if self.unread:\n", "        if False:\n")
@pytest.mark.parametrize("key,answer,title", [
    ("commit", 502, RED), ("workflows", 502, RED), ("workflows", "full", RED), ("runs", 502, RED), ("runs", "timeout", RED),
    ("runs", {"total_count": 500, "workflow_runs": [run_row("cancelled")]}, RED),
    ("workflows", {"total_count": 0, "workflows": []}, RED),
    ("pr", 502, OLD_GREEN), ("pr", [pull()] * 200, OLD_GREEN), ("pr", [pull(statusCheckRollup=None)], OLD_GREEN),
    ("dependabot", 403, ALERTS), ("dependabot", "full", ALERTS), ("dependabot", [{**alert(), "security_vulnerability": {}}], ALERTS)])
def test_a_failed_or_cut_read_is_not_checked(key, answer, title):
    text = report(Fake(**{key: answer}))
    assert number(text, title) == "not checked"
    assert "    not checked: alpha" in text         # the repo and the cause are named


@pytest.mark.planted(KM, "        if self.unread:\n", "        if False:\n")
@pytest.mark.parametrize("name,titles", [("keep/log.ndjson", (BACK, MERGED)), ("ledger.json", (RED, ALERTS))])
def test_an_unreadable_record_or_question_list_is_not_checked(world, name, titles):
    (world / name).write_text("{cut")
    text = report()
    assert [number(text, t) for t in titles] == ["not checked"] * 2


@pytest.mark.planted(KM, '    if not any(r["kind"] == "run_start" and new(r) for r in rows):', "    if False:")
@pytest.mark.parametrize("gone", [True, False])
def test_a_record_without_a_run_in_the_period_is_not_checked(world, gone):
    log = world / "keep" / "log.ndjson"
    if gone:
        log.unlink()
    else:
        log.write_text(log.read_text().replace(ago(0)[:4], "2020"))
    text = report()
    assert number(text, BACK) == number(text, MERGED) == "not checked"


@pytest.mark.planted(KM, '    return "found", line\n', '    return "notes", line\n')
@pytest.mark.parametrize("days", [8, 30])
def test_a_main_that_is_red_for_long_counts_once(days):
    flows = {"total_count": 2, "workflows": [
        {"id": n, "name": n, "state": "active", "path": f".github/workflows/{n}.yml"} for n in ("ci", "sec")]}
    text = report(Fake(runs=red_for(days), workflows=flows))
    assert number(text, RED) == "1" and f"red since {ago(days)}" in text


@pytest.mark.planted(KM, "        if days < RED_DAYS and not red[1]:", "        if False:")
def test_a_main_that_is_red_for_some_days_is_named_and_does_not_count():
    text = report(Fake(runs=runs(run_row("failure", ago(3)), run_row("success", ago(20), OLD))))
    assert number(text, RED) == "0" and "not longer than 7 days" in text


@pytest.mark.planted(KM, 'if any(run["conclusion"] == "success"', 'if any(run["conclusion"] == "never"')
def test_a_green_run_of_this_week_proves_that_main_was_not_red_for_longer():
    assert number(report(Fake(runs=runs(run_row("success", ago(2), OLD)))), RED) == "0"


@pytest.mark.planted(KM, '        return "unread", line\n', '        return "notes", line\n')
@pytest.mark.parametrize("rows", [[run_row("success", ago(20), OLD)], [run_row("failure", ago(20), OLD)]])
def test_a_head_without_a_run_and_no_green_run_this_week_is_not_checked(rows):
    assert number(report(Fake(runs=runs(*rows))), RED) == "not checked"


@pytest.mark.planted(KM, 'if main_asked(asked, _names(entry, repo), red[2]):', "if False:")
@pytest.mark.parametrize("key,status,result", [
    ("keep-alpha-main", "needs-you", ""), ("keep-Alpha-main", "done", "Owner answer B3: wait."),
    ("keep-alpha-main", "done", "Red. The operator chose: A1."), ("keep-question-alpha-12-red", "needs-you", ""),
    ("keep-question-alpha-12-revert", "needs-you", "")])
def test_an_owner_question_covers_a_red_main(world, key, status, result):
    book(world, key, status, result)
    text = report(Fake(runs=red_for(9)))
    assert number(text, RED) == "0" and "(the owner was asked)" in text


@pytest.mark.planted(KM, 'if main_asked(asked, _names(entry, repo), red[2]):', "if asked is not None:")
@pytest.mark.parametrize("key,status,result,day", [
    ("keep-alpha-main", "open", "", 0), ("keep-alpha-main", "dropped", "the operator chose: A1", 0),
    ("keep-alpha-main", "done", "Reminder due.", 0), ("keep-alpha-main", "needs-you", "", 10),
    ("keep-alpha-two-main", "needs-you", "", 0), ("keep-question-alpha-12-around", "needs-you", "", 0)])
def test_another_an_old_or_an_unanswered_question_does_not_cover_it(world, key, status, result, day):
    book(world, key, status, result, ago(day))
    assert number(report(Fake(runs=red_for(9))), RED) == "1"


def request(days, **more):
    return pull(createdAt=f"{ago(days)}T00:00:00Z", **more)


@pytest.mark.planted(KM, "        if int(found[1]) < GREEN_DAYS:", "        if False:")
def test_only_old_green_requests_count():
    rows = [request(13), request(14, number=2), request(30, number=3, mergeable="CONFLICTING"),
            request(30, number=4, statusCheckRollup=[{"conclusion": "FAILURE"}])]
    text = report(Fake(pr=rows))
    assert number(text, OLD_GREEN) == "2" and "alpha: #2 14 days" in text and "alpha: #3 30 days" in text


@pytest.mark.planted(KM, 'number = old if entry["mode"] == "merge" else apart', "number = old")
@pytest.mark.parametrize("mode", ["pr-only", "branch-note"])
def test_a_repo_without_mode_merge_is_counted_apart_and_named(mode):
    text = report(Fake(pr=[request(30)]), [{**MERGE, "mode": mode}])
    assert (number(text, OLD_GREEN), number(text, APART)) == ("0", "1") and "alpha: #1 30 days" in text


@pytest.mark.planted(KM, 'if level not in ("critical", "high") or not repair:', "if False:")
@pytest.mark.parametrize("other", [alert(level="medium"), alert(level="low")])
def test_an_open_alert_counts_only_with_a_level_and_a_repair(other):
    text = report(Fake(dependabot=[alert(1), alert(2, "critical"), other]))
    assert number(text, ALERTS) == "2" and "    open critical and high alerts with a known repair: 2" in text


@pytest.mark.planted(KM, " or not repair:", " or repair == 0:")
def test_an_alert_that_nobody_can_repair_does_not_count():
    text = report(Fake(dependabot=[alert(repair=None)]))
    assert number(text, ALERTS) == "0"


@pytest.mark.planted(KM, "        if wanted & keys:", "        if False:")
@pytest.mark.parametrize("key", ["keep-alpha-GHSA-aaaa-bbbb-cccc", "keep-alpha-cve-2026-1", "keep-alpha-alert-7"])
def test_a_question_about_an_alert_covers_that_alert_only(world, key):
    book(world, key)
    other = alert(8, ghsa="GHSA-other")
    other["security_advisory"]["cve_id"] = None
    text = report(Fake(dependabot=[alert(), other]))
    assert number(text, ALERTS) == "1" and "    open critical and high alerts with a known repair: 2" in text


@pytest.mark.planted(KM, "        if wanted & keys:", "        if keys:")
@pytest.mark.parametrize("key", ["keep-alpha-7", "keep-alpha-main", "keep-beta-alert-7"])
def test_another_question_does_not_cover_an_alert(world, key):
    book(world, key)
    assert number(report(Fake(dependabot=[alert()])), ALERTS) == "1"


def merged(pr, result="merged"):
    keep_log.append("merge_intent", repo="alpha", pr=pr, head=HEAD, base=OLD, failed={})
    if result:
        keep_log.append("merge_result", repo="alpha", pr=pr, head=HEAD, result=result, merge="c" * 40)


@pytest.mark.planted(KM, '            back.found.append(f"{name}: taken', '            back.notes.append(f"{name}: taken')
@pytest.mark.parametrize("last", ["merged", "opened"])        # a cut can hide the last row of the revert
def test_a_merge_that_was_taken_back_counts(last):
    for pr in (1, 2, 3):
        merged(pr)
    keep_log.append("revert", repo="alpha", pr=1, by=3, result=last)
    text = report()
    assert (number(text, BACK), number(text, MERGED)) == ("1", "2") and "alpha 1: taken back by 3" in text


@pytest.mark.planted(KM, 'result.get("result") == "merged" and new(result)', 'result.get("result") == "merged"')
def test_a_merge_from_before_the_date_or_a_refused_one_does_not_count(world):
    merged(1)
    log = world / "keep" / "log.ndjson"
    log.write_text(log.read_text().replace(f'"at": "{ago(0)[:4]}', '"at": "2020'))
    keep_log.append("run_start", run="r2", take_over=False)
    merged(2, "not merged")
    merged(3)
    assert number(report(), MERGED) == "1"


@pytest.mark.planted(KM, "        if is_open(state):", "        if False:")
@pytest.mark.parametrize("reverts,title", [(False, MERGED), (True, BACK)])
def test_a_merge_without_an_answer_is_not_checked(reverts, title):
    merged(1)
    merged(2, None)
    if reverts:
        keep_log.append("revert", repo="alpha", pr=1, by=2, result="opened")
    assert number(report(), title).startswith("not checked")


@pytest.mark.planted(KM, "    if not unread:\n", "    if True:\n")
@pytest.mark.parametrize("name,then,now", [
    ("one", "3", "not checked (off: updates; not known: alerts)"),
    ("two", "not checked (off: updates, issues, job; not known: main, alerts)",
     "not checked (off: updates; not known: alerts)"),
    ("new", "not checked (no record of that day)", "not checked (off: updates; not known: alerts)")])
def test_the_states_that_are_off_then_and_now(monkeypatch, name, then, now):
    monkeypatch.setattr(keep_repos, "private", lambda: {"exports": {}, "states_before": {
        "one": [["main", "alerts", "issues"], []], "two": [["updates", "issues", "job"], ["main", "alerts"]]}})
    text = report(Fake(**{"pr": [pull()], "secret-scanning": 404}), [{**MERGE, "name": name}])
    assert f"\n    states off on {keep_measure.BEFORE_DAY}: {then}\n    states off now: {now}\n" in text


@pytest.mark.planted(KM, "    rows = keep_log.read()\n", '    keep_log.append("part_done", part="x"); rows = keep_log.read()\n')
def test_the_command_only_reads(world, monkeypatch, capsys):
    fake = Fake(runs=red_for(9), pr=[request(30)], dependabot=[alert()])
    monkeypatch.setattr(keep_repos, "load", lambda: {"repos": [MERGE]})
    reader = keep_look.Reader(fake, pause=0)
    monkeypatch.setattr(keep_look, "Reader", lambda **_: reader)
    before = {p: p.read_bytes() for p in world.rglob("*") if p.is_file()}
    assert keep.main(["measure", "--since", "2026-12-27"]) == 0
    assert number(capsys.readouterr().out, RED) == "1"
    assert {p: p.read_bytes() for p in world.rglob("*") if p.is_file()} == before
    assert {tuple(c[1:3]) for c in fake.calls} == {("api", "-i"), ("pr", "list"), ("issue", "list")}
    assert not [c for c in fake.calls if {"-X", "--method", "-f", "-F", "--input"} & set(c)]


@pytest.mark.planted(KM, "    if since > datetime.now(timezone.utc).date():", "    if False:")
def test_a_date_in_the_future_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(keep_repos, "load", lambda: {"repos": []})
    assert keep.main(["measure", "--since", "2999-01-01"]) == 1
    assert "in the future" in capsys.readouterr().err
