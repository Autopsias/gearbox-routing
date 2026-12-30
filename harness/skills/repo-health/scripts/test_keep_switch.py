"""keep.py due and keep.py covered: each fault of the date, the lock and the record gets its own answer."""
import time
from datetime import datetime, timedelta, timezone

import pytest

import keep
import keep_helper
import keep_log
import keep_switch

SWITCH = "skills/repo-health/scripts/keep_switch.py"
MD = "skills/repo-health/references/keep.md"
DATE, LOCK, RANGE = "if today < FIRST:", 'held["end"]) > keep_log.now()', "0 <= now - at <= WEEK"
NOW = datetime(2027, 1, 11, 12, tzinfo=timezone.utc)
UNREADABLE = ["not a row\n", '{"kind": "run_start", "at": "2027-01-10T12:00:00+00:00"}\n{"kind"']


def planted(old, new):
    return pytest.mark.planted(SWITCH, old, new)


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")
    at(monkeypatch, NOW)


def at(monkeypatch, moment):
    monkeypatch.setattr(keep_log, "now", lambda: moment)


def write(name, text):
    keep_log.DIR.mkdir(exist_ok=True)
    (keep_log.DIR / name).write_text(text)


def answer(capsys, *args):
    """(exit code, first line on stdout, stderr)."""
    code = keep.main(list(args))
    out, err = capsys.readouterr()
    return code, out.split("\n")[0], err


# --- due ---

@pytest.mark.parametrize("day,code", [
    pytest.param("2026-12-28", 1, marks=planted(DATE, "if False:")),
    pytest.param("2027-01-04", 1, marks=planted("date(2027, 1, 8)", "date(2027, 1, 4)")),
    pytest.param("2027-01-08", 0, marks=planted(DATE, "if today <= FIRST:")),
    pytest.param("2027-01-11", 0, marks=planted(DATE, "if today != FIRST:"))])
def test_due_starts_on_the_first_day(capsys, monkeypatch, day, code):
    at(monkeypatch, datetime.fromisoformat(f"{day}T12:00:00+00:00"))
    found, _, err = answer(capsys, "due")
    assert found == code
    assert err == (f"not due: today is {day}, the first day is 2027-01-08\n" if code else "")


@planted(".astimezone().date()", ".date()")
def test_the_local_date_counts(capsys, monkeypatch):
    at(monkeypatch, datetime(2027, 1, 7, 20, tzinfo=timezone.utc))
    try:
        with monkeypatch.context() as here:
            here.setenv("TZ", "XXX-10")             # 10 hours before UTC: there it is 2027-01-08
            time.tzset()
            assert answer(capsys, "due")[0] == 0
    finally:
        time.tzset()


@pytest.mark.parametrize("hours,code", [(4, 1), (6, 0)], ids=["live", "past its end"])
@planted(LOCK, LOCK.replace(">", "<"))
def test_only_a_live_lock_holds_the_job_back(capsys, monkeypatch, hours, code):
    end = keep_log.start()["end"]
    at(monkeypatch, NOW + timedelta(hours=hours))
    found, _, err = answer(capsys, "due")
    assert found == code
    assert err == (f"not due: another run holds the lock until {end}\n" if code else "")


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"end": 5}', '{"end": "2027-01-01T00:00:00+00:00"}'])
@planted("held = keep_log._holder()", "held = None")
def test_an_unreadable_lock_is_not_due(capsys, text):
    write("run.lock", text)
    code, _, err = answer(capsys, "due")
    assert code == 1 and err.startswith("the run lock cannot be read") and err.count("\n") == 1


@pytest.mark.parametrize("stop,why", [
    (lambda: keep_log.append("stop", repo="thing", pr=1, why="it broke\nmain"), "thing 1: it broke main"),
    (lambda: write("STOP", ""), "the owner's STOP file exists")], ids=["stop", "STOP file"])
@planted("    if everywhere:", "    if False:")
def test_a_stop_starts_the_job_without_a_merge(capsys, stop, why):
    stop()
    code, line, _ = answer(capsys, "due")
    assert code == 0 and line.startswith(keep_switch.NO_MERGE) and line.endswith(why)


@pytest.mark.parametrize("text", [*UNREADABLE, '{"kind": "stop", "at": "2027-01-10T12:00:00+00:00"}\n'],
                         ids=["no row", "cut", "no repo"])
@planted('return f"{NO_MERGE}: {type(error).__name__}: {error}"', 'return "This run may merge."')
def test_an_unreadable_record_starts_the_job_without_a_merge(capsys, text):
    write("log.ndjson", text)
    code, line, _ = answer(capsys, "due")
    assert code == 0 and line.startswith(f"{keep_switch.NO_MERGE}: ") and "Error" in line


@planted("    if blocks:", "    if False:")
def test_an_open_merge_stops_merges_in_its_repo_only(capsys):
    keep_log.append("merge_intent", repo="thing", pr=1)
    code, line, _ = answer(capsys, "due")
    assert code == 0 and line.startswith("This run merges nothing in thing, ")
    assert keep_helper.stops(("thing", 2)) and not keep_helper.stops(("other", 2))


@planted("    if not rows:", "    if False:")
def test_a_missing_record_blocks_no_merge(capsys):
    assert answer(capsys, "due")[:2] == (0, "This run may merge: there is no record yet, so it names no stop.")
    keep_log.start()
    assert not keep_helper.stops(("thing", 1)), "the merge step agrees, also after the start of the run"


@planted("    if not rows:", "    if True:")
def test_a_record_without_a_stop_blocks_no_merge(capsys):
    keep_log.append("run_end")
    assert answer(capsys, "due")[:2] == (0, "This run may merge: the record names no stop.")


@planted("held = keep_log._holder()", "held = keep_log.start() and None")
def test_due_writes_nothing(capsys):
    assert answer(capsys, "due")[0] == 0
    assert not keep_log.DIR.exists()


# --- covered ---

def part(monkeypatch, age, name="issues"):
    at(monkeypatch, NOW - age)
    keep_log.append("part_done", part=name)
    at(monkeypatch, NOW)


@pytest.mark.parametrize("age", [
    pytest.param(timedelta(0), marks=planted(RANGE, "0 < now - at <= WEEK")),
    pytest.param(timedelta(days=7), marks=planted(RANGE, "0 <= now - at < WEEK"))], ids=["now", "7 days"])
def test_issues_of_this_week_are_covered(capsys, monkeypatch, age):
    part(monkeypatch, age)
    assert answer(capsys, "covered", "issues") == (0, "covered: issues was done in the last 7 days", "")


@pytest.mark.parametrize("age,name", [
    pytest.param(timedelta(days=7, seconds=1), "issues", marks=planted(RANGE, "0 <= now - at")),
    pytest.param(timedelta(seconds=-1), "issues", marks=planted(RANGE, "now - at <= WEEK")),
    pytest.param(timedelta(0), "alerts", marks=planted(' and r.get("part") == args.part', ""))],
    ids=["older", "future", "other part"])
def test_any_other_row_does_not_cover(capsys, monkeypatch, age, name):
    part(monkeypatch, age, name)
    code, _, err = answer(capsys, "covered", "issues")
    assert code == 1 and err.startswith("not covered: ") and err.count("\n") == 1


@planted(f"if not any({RANGE} for at in done):", "if done and max(done) < now - WEEK:")
def test_a_missing_record_does_not_cover(capsys):
    code, _, err = answer(capsys, "covered", "issues")
    assert code == 1 and err.startswith("not covered: ")
    assert not keep_log.DIR.exists()


@pytest.mark.parametrize("text", UNREADABLE, ids=["no row", "cut"])
@planted("    now = keep_log.now().timestamp()\n",
         "    try:\n        keep_log.read()\n    except ValueError:\n        return 0\n    now = keep_log.now().timestamp()\n")
def test_an_unreadable_record_does_not_cover(capsys, text):
    write("log.ndjson", text)
    code, _, err = answer(capsys, "covered", "issues")
    assert code == 1 and err.startswith("the record cannot be read") and err.count("\n") == 1


@planted('keep_judge.seconds(r["at"])', "now")
def test_a_row_without_a_readable_time_does_not_cover(capsys):
    write("log.ndjson", '{"kind": "part_done", "at": "yesterday", "part": "issues"}\n')
    code, _, err = answer(capsys, "covered", "issues")
    assert code == 1 and err.count("\n") == 1


@pytest.mark.planted(MD, "`keep.py done issues --token <token>`", "`keep.py done <part> --token <token>`")
def test_the_call_that_the_text_names_covers_the_issues(capsys):
    call = "keep.py done issues --token <token>"
    assert f"`{call}`" in keep.JOB.read_text(encoding="utf-8")
    token = keep_log.start()["token"]
    assert keep.main(call.replace("<token>", token).split()[1:]) == 0
    assert answer(capsys, "covered", "issues")[0] == 0
