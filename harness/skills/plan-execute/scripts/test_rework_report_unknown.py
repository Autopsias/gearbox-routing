"""rework_report: one row per place that reads a record, each driven with the data missing.

The expected value is "not known" (None, "unknown" or a count of its own), never a yes or a no.
"""
import collections
import json
import time

import pytest
import rework_notes as rn
import rework_report as rr
import rework_report_facts as facts
import rework_report_text as text
from _land_fixture import main_side
from test_main_conflict import _plan
from test_rework_notes import git
from test_rework_report import _plant
from worktree import git as wgit

SID = "s01"
CLOSED = (9.0, {"event": "plan_landed"})
PASSED = (9.0, {"event": "verify_passed", "session_ids": [SID], "then": "DONE"})


def row(event, at=5.0, **fields):
    return at, {"event": event, "session_ids": [SID], "gate": "g", **fields}


FAILURE = row("test_failures", at=1.0, tests=[["x::t", "x.py"]])


def note(*after, whole=True):
    return facts.note_of([FAILURE, *after], 0, SID, "g", whole)[0]


def attempt(*after, whole=True):
    return facts.next_attempt([FAILURE, *after], 0, SID, "g", "x::t", whole)[0]


def again(*after, done=True):
    return facts.repeated(facts.later_failures([FAILURE, *after], 0, SID), SID, {"x::t"}, done)


def named(*events, whole=True):
    return facts.named_before([row("main_conflict", **e) for e in events], 8, {"a.py"}, whole)


def compared(**change):
    event = {"result": "none", "files": [], "total": 0, "uncommitted_overlap": [], "uncommitted_total": 0, **change}
    return {k: v for k, v in event.items() if v != "gone"}


def placed(*rows, whole=True, unlisted=False):
    found = ([], [row("dispatch_started", at=1.0), *rows], whole) if rows or not unlisted else None
    return facts.place(found, 5, unlisted)


CASES = [
    ("merge: no reflog", lambda: facts.merged_between(None, None, 10, 20), None),
    ("merge: empty reflog", lambda: facts.merged_between([], [], 10, 20), None),
    ("merge: reflog starts too late", lambda: facts.merged_between([], [(15, "commit: a")], 10, 20), None),
    ("merge: a move that is no plain commit",
     lambda: facts.merged_between([], [(1, "commit: a"), (15, "merge origin/main: Fast-forward")], 10, 20), None),
    ("merge: positive proof of none", lambda: facts.merged_between([], [(1, "commit: a")], 10, 20), False),
    ("merge: no dispatch on record", lambda: facts.ran_alone([], SID), None),
    ("merge: dispatched beside another",
     lambda: facts.ran_alone([row("dispatch_started", session_ids=[SID, "s02"])], SID), None),
    ("reflog: git did not answer", lambda: facts.branch_reflog(lambda *a: None, "plan/p"), None),
    ("place: plan folder not listed", lambda: placed(unlisted=True), None),
    ("place: rows unread", lambda: placed(whole=False), None),
    ("place: no dispatch on record", lambda: facts.place(([], [], True), 5, False), None),
    ("place: plan not closed", lambda: placed(), "open"),
    ("place: closed", lambda: placed(CLOSED), "end"),
    ("named: no comparison", lambda: named(), None),
    ("named: only unknown ones", lambda: named({"result": "unknown"}), None),
    ("named: no file list", lambda: named(compared(files="gone")), None),
    ("named: no total", lambda: named(compared(total="gone")), None),
    ("named: overlap not compared", lambda: named(compared(uncommitted_overlap=None)), None),
    ("named: rows unread", lambda: named(compared(), whole=False), None),
    ("named: positive proof of none", lambda: named(compared()), False),
    ("note: no record", lambda: note(), None),
    ("note: record without tests", lambda: note(row("rework_note")), None),
    ("note: empty tests", lambda: note(row("rework_note", tests=[])), None),
    ("note: entry without noted", lambda: note(row("rework_note", tests=[{"id": "x::t"}])), None),
    ("note: the writer failed", lambda: note(row("rework_note_error", where="append")), None),
    ("note: rows unread", lambda: note(row("rework_note", tests=[{"noted": False}]), whole=False), None),
    ("note: positive proof of none", lambda: note(row("rework_note", tests=[{"noted": False}])), False),
    ("next: nothing recorded, plan open", lambda: attempt(), "unknown"),
    ("next: list without the test", lambda: attempt(row("test_failures", tests=[["y::t", "y.py"]])), "unknown"),
    ("next: list missing", lambda: attempt(row("test_failures")), "unknown"),
    ("next: failed run, no list, then a pass",
     lambda: attempt(row("gate_run", outcome="fail"), PASSED), "unknown"),
    ("next: rows unread", lambda: attempt(PASSED, whole=False), "unknown"),
    ("next: positive proof of a pass", lambda: attempt(PASSED), "passed"),
    ("next: positive proof of none", lambda: attempt(CLOSED), "none"),
    ("again: session not over", lambda: again(done=False), None),
    ("again: later list missing", lambda: again(row("test_failures")), None),
    ("again: later list cut", lambda: again(row("test_failures", tests=[[f"t{i}", "y.py"] for i in range(50)])), None),
    ("again: failed run with no list", lambda: again(row("gate_run", outcome="fail")), None),
    ("again: nothing wanted", lambda: facts.repeated([], SID, set(), True), None),
    ("again: list of an unknown session",
     lambda: facts.repeated([(None, {"x::t"}, False)], SID, {"x::t"}, True), None),
    ("again: positive proof of none", lambda: again(), False),
    ("remote: run without names or a pass", lambda: facts.named_in({"event": "gate_remote"})[1], False),
    ("done: a pass that awaits review",
     lambda: facts.settled([FAILURE, row("verify_passed", then="AWAITS_REVIEW")], 0, SID), False),
    ("done: positive proof by mark_done",
     lambda: facts.settled([FAILURE, row("mark_done", status="DONE")], 0, SID), True),
    ("done: a parked land is no close",
     lambda: facts.settled([FAILURE, row("plan_land_complete", outcome="parked")], 0, SID), False),
    ("done: positive proof by a landed plan",
     lambda: facts.settled([FAILURE, row("plan_land_complete", outcome="landed")], 0, SID), True),
    ("outside: file not recorded", lambda: facts.outside([("x", None)], {"a.py"}, True), (set(), True)),
    ("outside: touches not whole", lambda: facts.outside([("x", "x.py")], {"a.py"}, False), (set(), True)),
    # A failed attempt that left no whole list: "no repeat" is not proven.
    ("again: failed remote run with no names",
     lambda: again(row("gate_remote", phase="verify", cirun_exit=1)), None),
    ("again: failed run of another test gate", lambda: again(row("gate_run", gate="gate:o", outcome="fail")), None),
    ("again: another gate's list does not stand in",
     lambda: again(row("gate_run", outcome="fail"), row("test_failures", gate="o", tests=[["y::t", "y.py"]])), None),
    ("again: failed run of no session",
     lambda: again(row("gate_run", session_ids=[], phase="verify", outcome="fail")), None),
    ("again: the later list was not written", lambda: again(row("rework_note_error", where="record")), None),
    ("again: the test in a run of no session",
     lambda: facts.repeated([(None, {"x::t"}, True)], SID, {"x::t"}, True), None),
    ("again: a failed review is no test run",
     lambda: again(row("gate_run", gate="gate:llm-review-low", outcome="fail")), False),
    ("again: a passing remote run", lambda: again(row("gate_remote", phase="verify", cirun_exit=0)), False),
    ("remote: a timed-out run did not name all",
     lambda: facts.named_in({"event": "gate_remote", "cirun_exit": 124, "failed_tests": [["x", "x.py"]]})[1], False),
    # Git has whole seconds: a record in the second of a commit has no known order.
    ("named: warning in the second of the merge",
     lambda: named(compared(result="conflict", files=["a.py"], total=1, at=8.7)), None),
    ("named: that second names nothing", lambda: named(compared(), compared(at=8.7)), False),
    ("named: warning a second later", lambda: named(compared(at=9.0)), None),
    ("place: dispatch in the second of the merge", lambda: placed(row("dispatch_started", at=5.4)), None),
    ("merge: in the second of the failure", lambda: facts.merged_between([10], [(1, "commit: a")], 10.4, 20), None),
    ("merge: in the second of the pass", lambda: facts.merged_between([20], [(1, "commit: a")], 10, 20.4), None),
    ("merge: between", lambda: facts.merged_between([15], [], 10, 20), True),
    ("merge: reflog starts in that second", lambda: facts.merged_between([], [(10, "commit: a")], 10.4, 20), None),
]


def test_missing_data_is_not_known():
    assert len(CASES) > 30
    wrong = [(name, got) for name, call, expected in CASES if (got := call()) != expected]
    assert not wrong


@pytest.mark.parametrize("manifest", [None, "{}", '{"items": []}', '{"items": [{}]}', '{"items": [7]}',
                                      '{"items": [{"touches": [7]}]}', '{"items": [{"touches": []}]}',
                                      '{"items": [{"touches": "a.py"}, {"id": "b"}]}'])
def test_touches_of_a_manifest_that_cannot_say_are_not_whole(tmp_path, manifest):
    if manifest:
        (tmp_path / "manifest.json").write_text(manifest)
    assert facts.touches([tmp_path])[1] is False


@pytest.mark.parametrize("counts,out,keys", [
    ({"gates": 1, "note_unknown": 1}, "notes_out", ("repeat_noted", "repeat_unnoted", "main")),
    ({"gates": 1, "unnoted": 1, "repeat_unnoted_unknown": 1}, "notes_out", ("repeat_unnoted",)),
    ({"runs": 1}, "remote_out", ("outside", "repeated")),
    ({"runs": 1, "classified": 1, "outside": 1, "repeat_unknown": 1}, "remote_out", ("repeated",)),
    ({"merges": 1, "errors": 1}, "merges_out", ("conflicted", "named", "not_named")),
])
def test_a_count_with_nothing_known_is_not_a_zero(counts, out, keys):
    got = getattr(text, out)(collections.Counter(counts))
    assert [got[k] for k in keys] == [rr.NOT_MEASURED] * len(keys), got


@pytest.mark.parametrize("merge,expected", [(False, 1), (True, "not measured")])
def test_a_merge_with_no_plan_branch_in_its_subject_is_not_read_as_no_merge(tmp_path, merge, expected):
    """The history list drops that merge; the reflog of the plan branch still shows the move."""
    fx, plan, tree = _plan(tmp_path)
    time.sleep(1.1)                          # the reflog has whole seconds: the branch exists before the failure
    _plant(plan, "dispatch_started", session_ids=[SID])
    _plant(plan, "test_failures", session_ids=[SID], gate="redx", tests=[["x::t", "x.py"]])
    _plant(plan, "rework_note", session_ids=[SID], gate="redx",
           tests=[{"id": "x::t", "noted": True, "main_commit": "abc", "other_plans": []}])
    if merge:
        main_side(fx, "src/a.py", "A = 2\n")
        wgit(["fetch", "-q", "origin"], tree, check=True)
        wgit(["merge", "-q", "--no-ff", "-m", "sync", "origin/main"], tree, check=True)
    _plant(plan, "gate_run", session_ids=[SID], gate="gate:redx", outcome="pass")
    n = rr.report(time.time() - 86400, time.time() + 60, [plan.parent])["notes"]
    assert n["passed_without_merge"] == expected, n


def test_a_repository_without_origin_head_says_that_main_was_taken(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "first")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    skipped = collections.Counter()
    rr._merges_of_main(tmp_path, 0, time.monotonic() + 30, skipped)
    assert skipped["repositories with no origin/HEAD, main taken as the default"] == 1


def _remote_run(plan, **fields):
    _plant(plan, "gate_remote", phase=fields.pop("phase", "verify"), key_session=SID, **fields)


def _manifest(tmp_path):
    plan = tmp_path / "_plans" / "p"
    plan.mkdir(parents=True)
    (plan / "manifest.json").write_text(json.dumps({"items": [{"touches": "tests/in.py"}]}))
    return plan


def _ids(file, n):
    return [[f"{file}::t{i}", file] for i in range(n)]


@pytest.mark.parametrize("file,classified,unknown", [("tests/in.py", 0, 0), ("tests/out.py", 1, 1)])
def test_a_cut_remote_list_cannot_say_no(tmp_path, file, classified, unknown):
    plan = _manifest(tmp_path)
    _remote_run(plan, cirun_exit=1, failed_tests=_ids(file, facts.REMOTE_CAP))
    _plant(plan, "plan_landed")
    data = rr.report(0, time.time() + 60, [plan.parent])
    r = data["remote_rule"]
    assert (r["classified"], r["repeat_unknown"]) == (classified, unknown), data


def test_a_later_run_with_no_phase_cannot_say_no(tmp_path):
    plan = _manifest(tmp_path)
    _remote_run(plan, cirun_exit=1, failed_tests=_ids("tests/out.py", 1))
    _remote_run(plan, phase=None, cirun_exit=1, failed_tests=_ids("tests/out.py", 1))
    _plant(plan, "plan_landed")
    r = rr.report(0, time.time() + 60, [plan.parent])["remote_rule"]
    assert (r["repeated"], r["repeat_unknown"]) == (rr.NOT_MEASURED, 1), r


# The writer drops a test name it cannot prove whole. Its list then says so, and the report says "not known".
X, Y = "tests/test_a.py::test_x", "tests/test_a.py::test_y"
SEEN = f"FAILED {Y} - boom\n"       # a whole line, so that the writer records a list at all


def _written(tmp_path, first, later, noted):
    """The notes of a session whose two attempts both go through the real writer."""
    plan = _manifest(tmp_path)
    for attempt, (output, remote) in enumerate((first, later)):
        rn.record(plan, SID, {"rework_count": attempt}, "redx", output, [{"name": "redx", "kind": "argv"}], remote)
        if not attempt:
            _plant(plan, "rework_note", session_ids=[SID], gate="redx",
                   tests=[{"id": X, "noted": noted, "main_commit": "abc", "other_plans": []}])
    _plant(plan, "verify_passed", session_ids=[SID], then="DONE")
    return rr.report(0, time.time() + 60, [plan.parent])["notes"]


@pytest.mark.parametrize("output", [
    "FAILED tests/test_a.py::test_x",
    "FAILED tests/test_a",
    "FAIL",
    "FAILED tests/test_a.py::test_x[1] - boom\n",
    "[unit] FAILED tests/test_a.py::test_x - boom\n",
    "\x1b[31mFAILED\x1b[0m tests/test_a.py::test_x - boom\n",
    "2 failed, 3 passed in 0.10s\n",
    "=========== 1 failed, 1 error in 65.00s (0:01:05) ===========\n",
])
def test_a_later_local_list_with_a_dropped_name_cannot_say_no(tmp_path, output):
    n = _written(tmp_path, (f"FAILED {X} - boom\n", None), (SEEN + output, None), True)
    assert (n["repeat_noted"], n["repeat_noted_unknown"]) == (rr.NOT_MEASURED, 1), n


@pytest.mark.parametrize("output,failed", [
    ("…_a.py::test_x - boom\n" + SEEN, None),                             # an excerpt that lost its start
    ("", [[Y, "tests/test_a.py"], ["tests/test_a.py::test_x[1]", "tests/test_a.py"]]),
])
def test_a_cut_start_or_a_remote_parameter_cannot_say_no(tmp_path, output, failed):
    n = _written(tmp_path, (f"FAILED {X} - boom\n", None), (output, failed), True)
    assert (n["repeat_noted"], n["repeat_noted_unknown"]) == (rr.NOT_MEASURED, 1), n


@pytest.mark.parametrize("length,count", [(300, 1), (20, 50)])
def test_a_remote_list_past_a_limit_cannot_say_no(tmp_path, length, count):
    """An id the runner cut, and more ids than the writer keeps."""
    failed = [[Y, "a.py"]] + [[f"t{i}".ljust(length, "x"), "a.py"] for i in range(count)]
    n = _written(tmp_path, (f"FAILED {X} - boom\n", None), ("", failed), True)
    assert (n["repeat_noted"], n["repeat_noted_unknown"]) == (rr.NOT_MEASURED, 1), n


def test_a_first_list_with_a_dropped_name_cannot_say_no_for_an_unnoted_gate(tmp_path):
    n = _written(tmp_path, (SEEN + f"FAILED {X}", None), (f"FAILED {X}x - boom\n", None), False)
    assert n["repeat_unnoted"] == rr.NOT_MEASURED, n


def test_a_whole_list_can_still_say_no(tmp_path):
    output = SEEN + "ERROR    app:x.py:4 a log record\n1 failed, 2 xfailed in 0.10s\n"
    n = _written(tmp_path, (f"FAILED {X} - boom\n", None), (output, None), True)
    assert (n["repeat_noted"], n["repeat_noted_unknown"]) == (0, 0), n


def test_one_very_long_line_does_not_stall_the_writer():
    started = time.monotonic()
    rn._local_tests("1 " + "a" * 900_000)
    rn._cut("1 " + "a" * 900_000)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("declared,name,hit", [
    ("tests", "tests/test_a.py", True),
    ("tests/", "tests/test_a.py", True),
    ("tests/*.py", "tests/test_a.py", True),
    ("tests/*.py", "pkg/tests/test_a.py", True),
    ("**/test_a.py", "test_a.py", True),
    ("test", "tests/test_a.py", False),
    ("src/*.py", "tests/test_a.py", False),
    ("tests/test_b.py", "tests/test_a.py", False),
])
def test_a_declared_folder_or_pattern_counts_as_changed(declared, name, hit):
    assert rn._touched({declared}, name) is hit
