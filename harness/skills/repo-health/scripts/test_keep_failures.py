"""keep_failures.py: a failure is ours only when it is surely new.

The logs have the form of GitHub Actions and pytest."""
from types import SimpleNamespace

import pytest

import keep_failures as kf

# .github/workflows/ci.yml
CI = """jobs:
  preflight: {name: Preflight}
  test-api-shards:
    name: Test API Shards
    needs: [preflight]
    strategy: {matrix: {shard: "${{ fromJSON('[1,2,3,4]') }}"}}
  test-api: {name: Test API, needs: [preflight, test-api-shards]}
  validate-docs: {name: Validate docs, needs: preflight}
  ci-ok: {name: ci-ok, needs: [preflight, test-api, validate-docs]}
"""
SHARD, SUMS = "Test API Shards (%d)", {"Test API": "All shards green", "ci-ok": "Verify upstream jobs did not fail"}
SPOOL = "tests/unit/api/test_cart.py::test_cart_is_empty_after_payment"
TASK = "tests/unit/shop/test_orders.py::test_order_keeps_its_state"
PARITY = ("scripts/test_client.py::test_a_slow_client_and_a_client_that_ends_give_different_errors"
          "[0.5-20-did not answer within %s seconds]")
STOP = "!!!!!!!!!!!!!!!!!!!!!!!!!! stopping after 1 failures !!!!!!!!!!!!!!!!!!!!!!!!!!!"


def pytest_log(*failed, more=()):
    lines = [*(f"FAILED {name} - AssertionError: Regex pattern did not match." for name in failed), *more,
             f"= {len(failed)} failed, 3660 passed, 21 skipped in 138.39s (0:02:18) =" if failed else
             "= 3661 passed, 21 skipped in 138.39s (0:02:18) ="]
    return "".join(f"2026-12-14T10:51:13.7871942Z {line}\n" for line in lines)


@pytest.fixture
def run(monkeypatch):
    """run({shard: log or end of the job}, sums=the jobs that sum up, text=the workflow file) -> Seen."""
    logs = []
    monkeypatch.setattr(kf.kp, "_run", lambda argv: logs[int(argv[-1].split("/")[-2])].encode())

    def job(name, end, log="", **steps):
        logs.append(log)
        return {"name": name, "id": len(logs) - 1, "conclusion": end,
                "steps": [{"name": n, "number": i, "conclusion": e} for i, (n, e) in enumerate(steps.items())]}

    def seen(shards, sums=("Test API", "ci-ok"), text=CI, agentic="success", more=()):
        jobs = [job("Preflight", "success", **{"Set up": "success"}),
                job("Validate docs", agentic, **{"Set up": "success", "Validate": agentic})]
        for number, log in shards.items():
            end = log if log in ("cancelled", "skipped") else "failure" if " failed" in log else "success"
            jobs.append(job(SHARD % number, end, log, **{"Set up": "success", "Run tests": end}))
        for name, step in SUMS.items():
            jobs.append(job(name, "failure" if name in sums else "success",
                            **{step: "failure" if name in sums else "success"}))
        jobs += [job(*one[:2], *one[2:3], **one[3]) for one in more]
        monkeypatch.setattr(kf.km, "api_all", lambda *a: jobs)
        red = any(j["conclusion"] in kf.RED for j in jobs)
        return kf.Seen("repos/x/y", {"id": 1, "conclusion": "failure" if red else "success"}, text)

    return seen


GREEN = {n: pytest_log() for n in (1, 2, 3, 4)}
TWICE = {n: log * 2 for n, log in GREEN.items()}        # a step with two sessions
LEFT_OUT = pytest_log().replace("21 skipped", "21 skipped, 9 deselected")       # one repo runs pytest -m "not ..."


def said(run, mine, base, known=(), **more):
    """compare() of {shard: log} after the merge with {shard: log} before it."""
    red = any(" failed" in log for log in base.values())
    return kf.compare(run({**GREEN, **mine}, **more), run({**GREEN, **base}, sums=SUMS if red else ()), set(known))[0]


# --- whole names ---

@pytest.mark.parametrize("line,name", [
    (PARITY % "0.5" + " - AssertionError: Regex pattern did not match.", PARITY % "0.5"),
    ("a.py::test_x[1 - 2] - AssertionError", "a.py::test_x[1 - 2]"), ("a.py::test_x[1 - 3]", "a.py::test_x[1 - 3]"),
    ("a.py::T::test_x - assert [1] - [2]", "a.py::T::test_x"), ("a.py - ImportError: no", "a.py"),
    ("a.py::test_x[1] - assert [1] == [2]", None), ("a.py::test_x[1 - ...", None)])
def test_a_name_is_whole_or_unknown(line, name):
    log = f"2026-12-27T18:11:34.9Z FAILED {line}\n2026-12-27T18:11:35.0Z 1 failed, 4382 passed in 206.62s (0:03:26)\n"
    assert kf.failed_tests(log) == (name and [name])


def test_the_title_of_the_traceback_tells_a_name_from_its_message():
    log = pytest_log("a.py::T::test_x[1] - assert [1] == [2]").replace(" - AssertionError: Regex pattern did not match.", "")
    title = "2026-12-14T10:51:13.7Z ______ T.test_x[1] ______\n"
    assert kf.failed_tests(log) is None and kf.failed_tests(title + log) == ["a.py::T::test_x[1]"]


@pytest.mark.parametrize("more,end", [((), 1), ((STOP,), 0), (("INTERNALERROR> x",), 0), (
    ("!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!",), 0)])
def test_a_session_that_was_stopped_did_not_run_to_its_end(more, end):
    assert kf.full_sessions(pytest_log(more=more)) == end and not kf.full_sessions("no count\n")


# --- ours, or not ---

def test_another_parameter_of_the_same_test_is_new(run):
    assert said(run, {2: pytest_log(PARITY % "1 - 5")}, {2: pytest_log(PARITY % "1 - 9")}) == "red_ours"


@pytest.mark.parametrize("mine,base,result", [
    ({2: pytest_log(TASK)}, {}, "red_ours"),
    ({2: pytest_log(TASK, SPOOL)}, {2: pytest_log(SPOOL)}, "red_ours"),
    ({4: pytest_log(TASK)}, {2: pytest_log(TASK)}, "red_other"),
    ({2: pytest_log(TASK), 4: pytest_log(TASK)}, {2: pytest_log(TASK)}, "unknown"),
    ({2: pytest_log(TASK)}, {2: pytest_log(SPOOL, more=[STOP])}, "unknown"),
    ({2: pytest_log(TASK)}, {3: pytest_log(SPOOL, more=[STOP])}, "unknown"),
    ({2: pytest_log() + pytest_log(TASK)}, {2: pytest_log(SPOOL)}, "unknown"),
    ({2: pytest_log() + pytest_log(TASK)}, {**TWICE, 2: pytest_log() + pytest_log(SPOOL)}, "red_ours"),
    ({2: pytest_log() + pytest_log(TASK)}, {}, "unknown"),
    ({2: pytest_log(TASK)}, {2: LEFT_OUT}, "unknown"), ({2: pytest_log(TASK)}, {4: LEFT_OUT}, "unknown"),
    ({2: pytest_log(TASK).replace("21 skipped", "21 skipped, 9 deselected")}, {2: LEFT_OUT}, "red_ours"),
    ({2: pytest_log(TASK)}, {3: "cancelled"}, "unknown"), ({2: pytest_log(TASK)}, {2: "no count\n"}, "unknown"),
    ({2: pytest_log(TASK)}, {2: pytest_log(TASK.replace("shop/", "api/"))}, "unknown")],
    ids=["new", "one more", "weak test in another shard", "in two shards now", "stopped before", "other shard stopped",
         "its session never began before", "both sessions ran before",
         "one session was green before", "left out before", "left out in another shard before", "as many left out before",
         "other shard cancelled", "no count before", "same name in another file"])
def test_a_red_test_is_ours_only_when_it_is_surely_new(run, mine, base, result):
    assert said(run, mine, base) == result


@pytest.mark.parametrize("sums,agentic,base,result", [
    # only the jobs that sum up are new: their cause was there before, or is not known
    (("Test API", "ci-ok"), "success", {2: pytest_log(TASK, more=[STOP])}, "unknown"),
    # a cause by itself that ran before decides, also beside a test that is not sure
    (("Test API", "ci-ok"), "failure", {2: pytest_log(SPOOL, more=[STOP])}, "red_ours")])
def test_a_job_that_sums_up_others_is_no_cause(run, sums, agentic, base, result):
    mine = run({**GREEN, 2: pytest_log(TASK)}, sums=sums, agentic=agentic)
    assert [mine.needs.sums_up(j) for j in (*SUMS, SHARD % 2)] == [True, True, False]
    before = run({**GREEN, **base}, sums=() if result == "unknown" else SUMS)
    assert kf.compare(mine, before, set())[0] == result


def test_a_job_that_is_not_in_the_file_for_sure_keeps_the_strict_reading(run):
    for text in ("", "jobs: [", CI.replace("name: Test API,", "name: 'Test ${{ x }}',"),
                 CI.replace("{name: Preflight}", "{uses: ./x.yml}")):
        with pytest.raises(kf.Unknown, match="names of the failed tests of Test API"):
            run({**GREEN, 2: pytest_log(TASK)}, text=text)


def test_a_cut_job_makes_no_sum_job_a_cause(run):
    cut = {**GREEN, 2: "cancelled"}
    assert kf.compare(run(cut), run(GREEN, sums=()), set())[0] == "unknown"
    assert kf.compare(run(cut, sums=["ci-ok"], text=""), run(GREEN, sums=()), set())[0] == "unknown"


def test_a_step_that_its_own_condition_skipped_holds_no_tests(run):
    """your-private-harness: parts (gates) skips the step Tests, the parts 1 to 4 run it."""
    text = "jobs:\n  parts: {strategy: {matrix: {part: [gates, 1]}}}\n  verify: {needs: parts}\n"

    def part(gates, early="success"):
        return [("parts (gates)", "failure" if "failure" in (gates, early) else "success", "",
                 {"Set up Python": early, "Tests": "skipped", "File-size ratchet": gates}),
                ("parts (1)", "success", pytest_log(), {"Tests": "success"})]

    failure, other = ("parts", "Tests", PARITY % "0.5"), SimpleNamespace(sessions=1, chosen={"parts": 0})
    assert run({}, sums=(), text=text, more=part("success")).surely_without(failure, other)
    assert run({}, sums=(), text=text, more=part("failure")).surely_without(failure, other)
    assert not run({}, sums=(), text=text, more=part("success", early="failure")).surely_without(failure, other)


def test_tests_in_a_job_with_two_failed_steps_have_no_sure_step(run):
    more = [("lint", "failure", pytest_log(TASK), {"Unit": "failure", "Audit": "failure"})]
    with pytest.raises(kf.Unknown, match="which of its failed steps"):
        run(GREEN, sums=(), more=more)


@pytest.mark.parametrize("needs,before,result", [
    (True, "cancelled", "unknown"), (False, "cancelled", "unknown"), (True, "success", "red_ours"),
    (False, "success", "red_ours")])
def test_one_failure_that_ran_before_does_not_speak_for_one_that_did_not(run, needs, before, result):
    """your-private-harness: verify was green before, but the part that is red now did not run then."""
    text = "jobs:\n  parts: {strategy: {matrix: {part: [gates]}}}\n  verify: {needs: parts}\n" if needs else ""

    def jobs(gates, verify):
        return [("parts (gates)", gates, "", {"File-size ratchet": gates}),
                ("verify", verify, "", {"Require every part to have passed": verify})]

    mine = run({}, sums=(), text=text, more=jobs("failure", "failure"))
    assert kf.compare(mine, run({}, sums=(), text=text, more=jobs(before, "success")), set())[0] == result


@pytest.mark.parametrize("text,result", [
    ("jobs:\n  linux: {name: Tests (Linux)}\n  mac: {name: Tests (macOS)}\n", "unknown"),
    ("jobs:\n  tests: {name: Tests, strategy: {matrix: {os: [Linux, macOS]}}}\n", "red_other")])
def test_only_the_jobs_of_one_matrix_are_one_group(run, text, result):
    """The same test failed on macOS before the merge, and fails on Linux after it."""
    def jobs(red):
        return [(f"Tests ({name})", "failure" if name == red else "success", pytest_log(*[TASK] * (name == red)),
                 {"Run tests": "failure" if name == red else "success"}) for name in ("Linux", "macOS")]

    mine, base = (run({}, sums=(), text=text, more=jobs(red)) for red in ("Linux", "macOS"))
    assert kf.compare(mine, base, set())[0] == result


@pytest.mark.parametrize("frames,name", [
    (["tests/test_cart.py:13: in test_save", "tests/helpers.py:42: AssertionError"], "tests/test_cart.py::test_save"),
    (["tests/test_cart.py:13: ", "tests/helpers.py:42: AssertionError"], "tests/test_cart.py::test_save"),
    (["tests/conftest.py:9: in fill", "tests/helpers.py:42: AssertionError"], None), ([], None)])
def test_a_traceback_names_the_file_of_the_test_and_not_of_its_helper(frames, name):
    log = "\n".join(["________ test_save ________", *frames, "1 failed, 25 passed in 1.24s"])
    assert kf.failed_tests(log) == (name and [name])
