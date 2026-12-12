"""correctness_log.py: each rule has a planted case and a control. Only HOME is replaced."""
import json
import multiprocessing as mp
from datetime import date

import pytest

import correctness_areas as areas
import correctness_log as cl
import proof_run as pr
from test_correctness_areas import git, notes, repo_with

D = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path


def claim(i="D1", cause="two-hashes", at="src/a.py:3"):
    return {"id": i, "root_cause": cause, "invariant": "INV-1", "at": at, "test_file": "t.py",
            "defect_cases": ["bad"], "control_cases": ["good"], "known": False}


def verdict(c, v="proven", bad="assertion", good="passed"):
    return {"id": c["id"], "root_cause": c["root_cause"], "verdict": v, "reason": v, "known": False,
            "cases": [{"name": n, "run": 1, "outcome": o} for n, o in (("bad", bad), ("good", good))]}


def make(tmp, name="r1", key="k1", claims=None, results=None, **meta):
    """A run folder; results=None writes the verdict `proven` for each claim, results=False writes none."""
    run = tmp / "runs" / name
    (run / "tests").mkdir(parents=True)
    claims = [claim()] if claims is None else claims
    doc = {"repo": f"/x/{name}", "repo_key": key, "commit": "c" * 40, "area": "dedup", "paths": ["src"],
           "kind": "real", "usd": 4.0, "minutes": 7, "agent_status": "ok", "model_served": "opus", **meta}
    (run / "run.json").write_text(json.dumps(doc))
    (run / "claims.json").write_text(json.dumps({"invariants": [{"id": "INV-1"}], "suspects": 2, "defects": claims}))
    if results is not False:
        write_results(run, [verdict(c) for c in claims] if results is None else results)
    return run


def write_results(run, defects):
    (run / "results.json").write_text(json.dumps(
        {"network_blocked": True, "defects": defects, "inputs_sha256": pr.inputs_hash(run)}))


def adds():
    return [r for r in areas.read_log() if r["row"] == "add"]


def test_add_takes_cost_from_run_json_and_counts_from_the_files(home):
    row, new = cl.add(make(home), today=D)
    assert new and (row["model"], row["usd"], row["minutes"], row["date"]) == ("opus", 4.0, 7, "2026-12-10")
    assert row["status"] == "ok" and row["completed"]
    assert row["counts"] == {"invariants": 1, "suspects": 2, "claimed": 1, "proven": 1, "could_not_test": 0}


@pytest.mark.parametrize("kw,status,proven", [
    (dict(agent_status="budget"), "error", 1),
    (dict(agent_status=None), "error", 1),
    (dict(results=False), "not_run", None),
    (dict(results=[verdict(claim(), "not_run", "missing", "missing")]), "not_run", 0),
    (dict(results=[verdict(claim(), "not_proven", "error", "error")]), "not_run", 0),
    (dict(results=[verdict(claim(), "not_proven", "passed", "passed")]), "ok", 0),     # control: ran, nothing
    (dict(claims=[]), "ok", 0),                                                        # control: nothing claimed
])
def test_a_failed_run_is_never_a_run_that_found_nothing(home, kw, status, proven):
    row, _ = cl.add(make(home, **kw), today=D)
    assert (row["status"], row["completed"], row["counts"]["proven"]) == (status, status == "ok", proven)


def test_missing_claims_and_stale_results_give_null_counts(home):
    run = make(home)
    (run / "claims.json").unlink()
    row, _ = cl.add(run, today=D)
    assert row["status"] == "error" and row["counts"]["claimed"] is None and row["counts"]["proven"] is None
    stale = make(home, "r2")
    (stale / "tests" / "new.py").write_text("x")
    row, _ = cl.add(stale, today=D)
    assert (row["status"], row["counts"]["claimed"], row["counts"]["proven"]) == ("not_run", 1, None)


def test_add_is_idempotent_and_the_latest_row_is_the_one_charge(home):
    run = make(home)
    assert cl.add(run, today=D)[1] and not cl.add(run, today=date(2026, 12, 11))[1] and len(adds()) == 1
    write_results(run, [verdict(claim(), "not_proven", "passed")])
    meta = json.loads((run / "run.json").read_text())
    (run / "run.json").write_text(json.dumps({**meta, "usd": 6.5}))
    assert cl.add(run, today=D)[1] and len(adds()) == 2
    r = cl.report(today=D)
    assert (r["runs"], r["usd"], r["proven"]) == (1, 6.5, 0)


@pytest.mark.parametrize("kw,why", [
    (dict(kind="eval"), "eval run"),
    (dict(agent_status="error"), "no `add` row"),
    (dict(results=[verdict(claim(), "not_proven", "passed")]), "only a proven"),
])
def test_accept_refuses(home, kw, why):
    run = make(home, **kw)
    cl.add(run, today=D)
    with pytest.raises(cl.LogError, match=why):
        cl.accept(run, "D1", today=D)


def test_accept_needs_an_add_row_for_the_current_results(home):
    run = make(home)
    with pytest.raises(cl.LogError, match="no `add` row"):
        cl.accept(run, "D1")
    cl.add(run, today=D)
    (run / "results.json").write_text((run / "results.json").read_text() + " ")
    with pytest.raises(cl.LogError, match="run `add` again"):
        cl.accept(run, "D1")
    cl.add(run, today=D)
    assert cl.accept(run, "D1", "http://pr/1", today=D)["pr"] == "http://pr/1"


def test_one_root_cause_per_repo_and_one_file_unless_new_cause(home):
    first = make(home)
    cl.add(first, today=D)
    cl.accept(first, "D1", today=D)
    same_cause = make(home, "r2", claims=[claim(at="src/b.py:1")])             # two checkouts, one repo
    cl.add(same_cause, today=D)
    with pytest.raises(cl.LogError, match="already accepted for this repo"):
        cl.accept(same_cause, "D1")
    same_file = make(home, "r3", claims=[claim(cause="other", at="src/./a.py:9")])
    cl.add(same_file, today=D)
    with pytest.raises(cl.LogError, match="--new-cause"):
        cl.accept(same_file, "D1")
    cl.accept(same_file, "D1", new_cause=True, today=D)
    other_repo = make(home, "r4", key="k2")                                     # control: another repo
    cl.add(other_repo, today=D)
    cl.accept(other_repo, "D1", today=D)
    r = cl.report(today=D)
    assert (r["completed_repos"], r["accepted_root_causes"]) == (2, 3)


def test_accept_refuses_a_proven_defect_with_no_location(home):
    run = make(home, claims=[claim(at="nowhere")])
    cl.add(run, today=D)
    with pytest.raises(cl.LogError, match="file:line"):
        cl.accept(run, "D1", today=D)


def _both(run, q):
    cl.add(run, today=D)
    try:
        cl.accept(run, "D1", today=D)
        q.put("accepted")
    except cl.LogError:
        q.put("refused")


def test_ledger_mutations_are_idempotent_under_contention(home):
    run = make(home)
    ctx = mp.get_context("fork")
    q = ctx.Queue()
    ps = [ctx.Process(target=_both, args=(run, q)) for _ in range(8)]
    for p in ps:
        p.start()
    got = sorted(q.get(timeout=120) for _ in ps)
    for p in ps:
        p.join()
    assert got == ["accepted"] + ["refused"] * 7
    assert [r["row"] for r in areas.read_log()] == ["add", "accept"]


def ledger(home, repos=("k1", "k2", "k3"), usd=(4.0, 4.0, 4.0), causes=2, when=D, **meta):
    for i, (key, cost) in enumerate(zip(repos, usd)):
        run = make(home, f"r{i}", key=key, claims=[claim(cause=f"c{i}", at=f"src/f{i}.py:1")], usd=cost, **meta)
        cl.add(run, today=when)
        if i < causes:
            cl.accept(run, "D1", today=when)


@pytest.mark.parametrize("kw,today,want", [
    (dict(), D, "keep"),
    (dict(repos=("k1", "k2"), usd=(1, 1)), D, "not enough runs"),                # 2 repos
    (dict(repos=("k1", "k1", "k2")), D, "not enough runs"),                      # two checkouts of one repo
    (dict(repos=("k1", "k2"), usd=(1, 1)), date(2026, 12, 30), "not enough runs"),
    (dict(repos=("k1", "k2"), usd=(1, 1)), date(2026, 12, 31), "remove"),
    (dict(causes=1, usd=(1, 1, 1)), D, "remove"),                                # 1 root cause
    (dict(usd=(10, 5, 5)), D, "keep"),                                           # $10.00 each
    (dict(usd=(10.02, 5, 5)), D, "remove"),                                      # $10.01 each
    (dict(usd=(1, 1, None)), D, "remove"),                                       # a row with no price
    (dict(kind="eval", causes=0), D, "not enough runs"),
])
def test_the_bar(home, kw, today, want):
    ledger(home, **kw)
    r = cl.report(today=today)
    assert r["verdict"] == want, r


def test_a_row_with_no_price_is_named(home):
    ledger(home, usd=(1, 1, None))
    assert "no price (blocks keep): " in cl.format_report(cl.report(today=D))


def test_cost_counts_failed_runs_but_repos_need_a_completed_one(home):
    ledger(home, usd=(4, 4, 4))
    cl.add(make(home, "bad", key="k4", agent_status="error", usd=9.0), today=D)
    r = cl.report(today=D)
    assert (r["usd"], r["usd_per_cause"], r["completed_repos"], r["error"], r["verdict"]) == (21, 10.5, 3, 1, "remove")


def test_report_excludes_post_deadline_activity(home):
    ledger(home, repos=("k1", "k2"), usd=(4, 4), when=date(2026, 12, 30))        # control: the last day counts
    late = make(home, "late", key="k3", claims=[claim(cause="late")], usd=50.0)
    cl.add(late, today=date(2026, 12, 31))
    cl.accept(late, "D1", today=date(2026, 12, 31))
    r = cl.report(today=date(2027, 1, 2))
    assert (r["usd"], r["completed_repos"], r["accepted_root_causes"], r["verdict"]) == (8, 2, 2, "remove")
    assert [x["row"] for x in r["after_deadline"]] == ["add", "accept"]
    assert "after 2026-12-30, not counted:" in cl.format_report(r)


def readd(run, kind, when):
    meta = json.loads((run / "run.json").read_text())
    (run / "run.json").write_text(json.dumps({**meta, "kind": kind}))
    cl.add(run, today=when)


@pytest.mark.parametrize("history,counted", [
    ([("real", D)], True),                                                       # control
    ([("real", D), ("eval", D)], False),                                         # corrected to eval
    ([("eval", D), ("real", D)], True),                                          # control: corrected to real
    ([("eval", D), ("real", date(2026, 12, 31))], False),                        # real only after the deadline
    ([("real", D), ("eval", date(2026, 12, 31))], True),                         # a late change changes nothing
])
def test_the_latest_row_up_to_the_deadline_alone_says_what_a_run_is(home, history, counted):
    ledger(home, repos=("k1", "k2"), usd=(4, 4))
    run = make(home, "x", key="k3", claims=[claim(cause="third")], usd=1.0, kind=history[0][0])
    cl.add(run, today=history[0][1])
    if history[0][0] == "real":
        cl.accept(run, "D1", today=history[0][1])
    for kind, when in history[1:]:
        readd(run, kind, when)
    r = cl.report(today=date(2027, 1, 2))
    accepts = 2 + (counted and history[0][0] == "real")
    assert (r["runs"], r["completed_repos"], r["usd"], r["accepted_root_causes"], r["verdict"]) == (
        (3, 3, 9, accepts, "keep") if counted else (2, 2, 8, 2, "remove"))


def test_a_run_corrected_to_eval_frees_its_root_cause(home):
    first, second = make(home), make(home, "r2")
    cl.add(first, today=D)
    cl.accept(first, "D1", today=D)
    cl.add(second, today=D)
    with pytest.raises(cl.LogError, match="already accepted"):
        cl.accept(second, "D1", today=D)
    readd(first, "eval", D)
    cl.accept(second, "D1", today=D)
    assert cl.report(today=D)["accepted_root_causes"] == 1


def test_a_file_in_another_letter_case_needs_new_cause(home):
    first, other = make(home), make(home, "r2", claims=[claim(cause="other", at="SRC/A.py:3")])
    cl.add(first, today=D)
    cl.accept(first, "D1", today=D)
    cl.add(other, today=D)
    with pytest.raises(cl.LogError, match="--new-cause"):
        cl.accept(other, "D1", today=D)


@pytest.mark.parametrize("bad", [
    {"row": "add"}, {"row": "accept"}, {"row": "other"}, {"row": []}, {"usd": 10**400}, {"counts": {}},
])
def test_an_incomplete_log_row_is_a_named_error(home, capsys, bad):
    cl.add(make(home), today=D)
    log = areas.root_dir() / "runs.ndjson"
    good = log.read_text()
    log.write_text(good + json.dumps(bad if "row" in bad else {**json.loads(good), **bad}) + "\n")
    assert cl.main(["report"]) == 2 and "runs.ndjson:2" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["usd", "minutes"])
def test_a_number_too_big_for_a_float_is_no_number(home, key):
    assert cl.add(make(home, **{key: 10**400}), today=D)[0][key] is None


@pytest.mark.parametrize("bad", [None, 5, "good", ["x"], {"x": 1}, [["x"]]])
def test_no_value_in_an_agent_written_file_can_crash_the_log(home, bad):
    """Every field of claims.json and results.json in turn holds `bad`: the run is logged with its price,
    `accept` takes it or refuses by name, and the log stays readable."""
    c, v = claim(), verdict(claim())
    failed = verdict(claim(), "not_proven", "passed", "assertion")
    docs = [({**c, k: bad}, failed) for k in c] + [(c, {**v, k: bad}) for k in v]
    docs += [(c, {**failed, "cases": [{**failed["cases"][1], k: bad}]}) for k in ("name", "outcome")]
    for i, (claimed, result) in enumerate(docs):
        run = make(home, f"r{i}", key=f"k{i}", claims=[claimed], results=[result], usd=1.0)
        assert cl.add(run, today=D)[1]
        try:
            cl.accept(run, "D1", today=D)
        except cl.LogError:
            pass
    r = cl.report(today=D)
    assert (r["runs"], r["usd"]) == (len(docs), len(docs))


@pytest.mark.parametrize("path,status", [("claims.json", "error"), ("results.json", "not_run"), ("tests/t.py", "not_run")])
@pytest.mark.parametrize("how", ["link", "no access"])
def test_an_agent_written_file_that_cannot_be_read_still_has_its_charge(home, path, status, how):
    run = make(home)
    f = run / path
    f.unlink(missing_ok=True)
    if how == "link":
        f.symlink_to(run / "run.json")
    else:
        f.write_text("{}")
        f.chmod(0)
    row, new = cl.add(run, today=D)
    assert new and (row["status"], row["usd"]) == (status, 4.0) and cl.report(today=D)["usd"] == 4.0


def merged_checkouts(tmp):
    """(old, new): two checkouts of one repo; `new` has merged an unrelated history whose root sorts first."""
    new = repo_with(tmp, {"src/a.py": "# one invariant\n\n\n"})
    root = git(new, "rev-parse", "HEAD")
    git(new, "worktree", "add", "-q", "--detach", str(tmp / "old"))
    tree = git(new, "hash-object", "-w", "-t", "tree", "/dev/null")
    other = next(c for c in (git(new, "commit-tree", tree, "-m", f"import {i}") for i in range(500)) if c < root)
    git(new, "merge", "-q", "--allow-unrelated-histories", "-m", "import", other)
    return tmp / "old", new


def test_two_checkouts_stay_one_repo_after_a_merge_brings_in_a_smaller_root(home):
    old, new = merged_checkouts(home)
    runs = [pr.prepare(repo, "dedup", ["src"], test="pytest --junitxml={junit} {tests}") for repo in (old, new)]
    keys = [json.loads((run / "run.json").read_text())["repo_key"] for run in runs]
    assert keys[0] != keys[1]                                       # the smallest root did change
    for run in runs:
        (run / "claims.json").write_text(json.dumps({"invariants": [], "suspects": 0, "defects": [claim()]}))
        write_results(run, [verdict(claim())])
        meta = json.loads((run / "run.json").read_text())
        (run / "run.json").write_text(json.dumps({**meta, "usd": 1.0, "agent_status": "ok"}))
    cl.add(runs[0], today=D)
    assert areas.propose(new, notes(home, a="a.py"))["areas"][0]["evidence"]["quiet_run"] == "2026-12-10"
    cl.add(runs[1], today=D)
    cl.accept(runs[0], "D1", today=D)
    with pytest.raises(cl.LogError, match="already accepted for this repo"):
        cl.accept(runs[1], "D1", today=D)
    assert cl.report(today=D)["completed_repos"] == 1


def test_since_drops_runs_first_added_before_it(home):
    ledger(home)
    assert cl.report(since=D, today=D)["runs"] == 3
    assert cl.report(since=date(2026, 12, 11), today=D)["runs"] == 0


@pytest.mark.parametrize("v,bad,good,n", [
    ("not_run", "missing", "missing", 1),
    ("not_proven", "error", "passed", 1),
    ("not_proven", "skipped", "passed", 1),
    ("not_proven", "assertion", "assertion", 1),     # the control did not pass
    ("not_proven", "passed", "passed", 0),           # control: it was tested and is no defect
    ("proven", "assertion", "passed", 0),
])
def test_could_not_test_is_shown_and_does_not_change_the_verdict(home, v, bad, good, n):
    ledger(home)
    before = cl.report(today=D)
    cl.add(make(home, "x", key="k1", usd=0.0, results=[verdict(claim(), v, bad, good)]), today=D)
    r = cl.report(today=D)
    assert r["could_not_test"] == n and r["verdict"] == before["verdict"] == "keep"
    assert f"could not test: {n}" in cl.format_report(r)


def test_a_broken_log_is_a_named_error_and_proof_run_lines_are_ignored(home, capsys):
    cl.add(make(home), today=D)
    log = areas.root_dir() / "runs.ndjson"
    log.write_text(log.read_text() + '{"at": "x", "verdicts": []}\n')
    assert cl.report(today=D)["runs"] == 1
    log.write_text(log.read_text() + "torn\n")
    assert cl.main(["report"]) == 2 and "runs.ndjson:3" in capsys.readouterr().err


def test_a_pending_paid_call_is_an_unknown_charge_that_blocks_keep_until_reconciled(home):
    ledger(home)
    assert cl.report(today=D)["verdict"] == "keep"
    run = home / "runs" / "r2"
    meta = json.loads((run / "run.json").read_text())
    pending = {"kind": "start", "at": "2026-12-10T10:00:00"}
    (run / "run.json").write_text(json.dumps({**meta, "usd": 0.0, "agent_pending": pending}))
    row, new = cl.add(run, today=D)
    assert new and row["usd"] is None and "pending" in row["usd_reason"] and "'start'" in row["usd_reason"]
    r = cl.report(today=D)
    assert r["verdict"] != "keep" and r["unpriced"] == [str(run.resolve())], r
    (run / "run.json").write_text(json.dumps({**meta, "usd": 4.0}))          # a person read the cost, cleared the mark
    row, new = cl.add(run, today=D)
    assert new and (row["usd"], row["usd_reason"]) == (4.0, None)
    assert cl.report(today=D)["verdict"] == "keep"


@pytest.mark.parametrize("attempts,status", [
    (["ended", "timeout"], "not_run"),        # the first attempt's cases ran, the second never ended
    (["ended", "no_report"], "not_run"),
    ("broken", "not_run"),                    # a value of another shape never reads as two ended attempts
    (["ended", "ended"], "ok"),               # control
])
def test_a_run_whose_attempt_did_not_end_is_not_completed(home, attempts, status):
    v = verdict(claim(), "not_proven", "assertion", "passed")
    run = make(home, results=[{**v, "attempts": [{"status": a} for a in attempts] if isinstance(attempts, list)
                               else attempts}])
    row, _ = cl.add(run, today=D)
    assert (row["status"], row["completed"]) == (status, status == "ok")


def test_a_run_whose_control_is_missing_from_a_report_is_not_completed(home):
    """pytest -x stops at the defect's assertion: the control never runs. Not a completed run (control: it ran)."""
    ended = {"attempts": [{"status": "ended"}, {"status": "ended"}]}
    stopped = make(home, results=[{**verdict(claim(), "not_proven", "assertion", "missing"), **ended}])
    row, _ = cl.add(stopped, today=D)
    assert (row["status"], row["completed"], row["counts"]["could_not_test"]) == ("not_run", False, 1), row
    ran = make(home, name="r2", key="k2", results=[{**verdict(claim(), "not_proven", "assertion", "passed"), **ended}])
    assert cl.add(ran, today=D)[0]["completed"] is True


def test_a_start_refused_before_its_mark_is_priced_zero(home):
    """No max_usd in run.json: start refused before any paid call, so the row does not block keep."""
    run = make(home, results=False, agent_status=None, usd=None)
    row, _ = cl.add(run, today=D)
    assert (row["usd"], row["status"]) == (0, "error") and "never started" in row["usd_reason"]
    assert cl.report(today=D)["unpriced"] == []
    paid = make(home, name="r2", key="k2", results=False, agent_status="error", usd=None, max_usd=5.0)
    assert cl.add(paid, today=D)[0]["usd"] is None                  # control: a started run keeps its unknown price


def test_a_proven_defect_in_a_run_with_another_claims_missing_control_is_accepted(home):
    """D1 proven; D2's control never ran. The run stays completed, D1 is accepted, D2 is refused."""
    ended = {"attempts": [{"status": "ended"}, {"status": "ended"}]}
    d2 = claim("D2", "other-cause", "src/b.py:9")
    run = make(home, claims=[claim(), d2], results=[{**verdict(claim()), **ended},
                                                    {**verdict(d2, "not_proven", "assertion", "missing"), **ended}])
    row, _ = cl.add(run, today=D)
    assert (row["completed"], row["counts"]["could_not_test"]) == (True, 1), row     # J1: only D2 is lost
    assert cl.accept(run, "D1", today=D)["root_cause"] == "two-hashes"
    with pytest.raises(cl.LogError, match="only a proven"):
        cl.accept(run, "D2", today=D)
