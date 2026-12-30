"""cirun flow tests: a local bare repository is origin and cirun_fake_gh.py stands in for GitHub.

Every test asserts outcomes (exit code, ref gone from origin, tree unchanged, ledger content), not call lists.
"""
import json
import os
import signal
import subprocess
from pathlib import Path

import pytest

import cirun
import cirun_lib as L
from cirun_testkit import Env, TARGETS, sh

K = "20261201T000000Z-aaaaaa"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def make_dirty(env):
    env.write("a.txt", "two\n")
    sh(env.top, "git", "add", "a.txt")
    env.write("a.txt", "three\n")          # staged AND edited again
    env.write("staged.txt", "s\n")
    sh(env.top, "git", "add", "staged.txt")
    env.write("u.txt", "untracked\n")
    os.unlink(env.top / "gone.txt")         # deleted, not staged


def lines(env, sha):
    return sh(env.top, "git", "ls-tree", "-r", "--name-only", sha).split()


def test_snapshot_fidelity_leaves_status_head_and_index_identical(env, capsys):
    make_dirty(env)
    before = env.snap()
    sha = L.snapshot(str(env.top), "k", K, False)
    after = env.snap()
    sha_u = L.snapshot(str(env.top), "k", K, True)
    print("BEFORE porcelain:\n" + before[0], "\nBEFORE head", before[1], "\nBEFORE index sha256", before[2])
    print("AFTER  porcelain:\n" + after[0], "\nAFTER  head", after[1], "\nAFTER  index sha256", after[2])
    assert after == before and env.snap() == before
    assert {"?? u.txt", " D gone.txt", "A  staged.txt", "MM a.txt"} <= set(before[0].splitlines())
    assert sh(env.top, "git", "show", f"{sha}:a.txt") == "three" and "staged.txt" in lines(env, sha)
    assert "u.txt" not in lines(env, sha) and "gone.txt" not in lines(env, sha)
    assert "u.txt" in lines(env, sha_u)
    assert sh(env.top, "git", "rev-parse", f"{sha}^") == before[1]


def test_snapshot_fidelity_in_a_linked_worktree(env):
    wt = env.tmp / "linked"
    sh(env.top, "git", "worktree", "add", "-q", str(wt), "-b", "side")
    (wt / "a.txt").write_text("linked edit\n")
    (wt / "n.txt").write_text("new\n")
    def snap():
        idx = sh(wt, "git", "rev-parse", "--path-format=absolute", "--git-path", "index")
        return sh(wt, "git", "status", "--porcelain", "-uall"), sh(wt, "git", "rev-parse", "HEAD"), Path(idx).read_bytes()
    before = snap()
    sha = L.snapshot(str(wt), "k", K, False)
    assert snap() == before and sh(wt, "git", "show", f"{sha}:a.txt") == "linked edit"


def test_pass_runs_the_whole_flow_and_deletes_the_ref(env, capsys):
    env.pass_run()
    make_dirty(env)
    before = env.snap()
    code, out, _ = env.cirun(capsys, "--key", "PlanA")
    assert (code, out["reason"], out["cleanup"], out["failed"]) == (0, "passed", "done", [])
    assert env.origin_refs() == [] and env.snap() == before
    led = env.ledgers()[0]
    assert (led["status"], led["exit"], led["cleanup"], led["sha"], led["repo"]) == ("passed", 0, "done", out["sha"], "acme/Widget")
    assert led["key"] == "plana" and "acme__widget/plana/" in str(next(env.state.glob("cirun/*/*/*.json")))
    d = env.gh_state()["dispatches"][0]       # AF1 items 1 and 3: timeout is an input, the key is lower-cased
    assert d["timeout"] == "1800" and d["run_key"] == "plana" and d["ref"] == f"cirun/plana/{out['attempt']}" and d["shards"] == "1"
    # the pushed snapshot held the dirty content, not HEAD
    assert out["sha"] != before[1] and sh(env.top, "git", "show", f"{out['sha']}:a.txt") == "three"


def test_failed_tests_print_names_and_exit_1(env, capsys):
    env.pass_run(shards=2, exit_codes=[1, 0], junit={"1": ["pkg.mod::test_b", "pkg.mod::test_a"], "2": []})
    capsys.readouterr()
    code = cirun.main(["--repo", str(env.top), "--target", "unit", "--timeout", "120", "--", "-k", "x"])
    out = capsys.readouterr().out.splitlines()
    assert code == 1 and out[:2] == ["FAILED pkg.mod::test_a", "FAILED pkg.mod::test_b"] and out[-1].startswith("cirun: exit 1, tests_failed https://")
    assert env.origin_refs() == [] and env.ledgers()[0]["status"] == "failed"
    d = env.gh_state()["dispatches"][0]
    assert d["timeout"] == "120" and d["args_json"] == '["-k", "x"]' and d["shards"] == "2"


def test_spot_rerun_attempt_2_passing_gives_exit_0_and_records_run_attempt_2(env, capsys):
    # attempt 1 ends failed (spot interruption, no shard result); RunsOn reruns the job; attempt 2 passes
    # the rerun appears 2 min after attempt 1 ended (RunsOn Fleet looks every 2 min), so one 15 s look is not enough
    fail1 = {**env.done("failure"), "attempt": 1}
    env.view(*[fail1] * 8, {**inprog(env), "attempt": 2}, {**env.done("success"), "attempt": 2})
    env.gh_state({"artifact": {"summary": {"exit": 0, "run_attempt": 2, "shards": [{"i": 1, "exit": 0, "duration_s": 1.0}]}, "junit": {}}})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (0, "passed")
    assert env.ledgers()[0]["run_attempt"] == 2 and env.origin_refs() == []
    # a summary left by attempt 1 is never taken as the verdict of a run now on attempt 2
    env.view({**env.done("success"), "attempt": 2})
    env.gh_state({"artifact": {"summary": {"exit": 0, "run_attempt": 1, "shards": [{"i": 1, "exit": 0, "duration_s": 1.0}]}, "junit": {}}})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "no_result")


def test_rerun_queued_after_ten_minutes_is_waited_on(env, capsys):
    # createdAt is not reset by a rerun: attempt 2 is timed from startedAt, so a long attempt 1 does not trip the queue clock
    old = L.iso(env.clock.now() - __import__("datetime").timedelta(minutes=15))
    queued = {**inprog(env, started=False), "attempt": 2, "createdAt": old, "startedAt": L.iso(env.clock.now())}
    env.view({**env.done("failure"), "attempt": 1}, queued, {**env.done("success"), "attempt": 2})
    env.gh_state({"artifact": {"summary": {"exit": 0, "run_attempt": 2, "shards": [{"i": 1, "exit": 0, "duration_s": 1.0}]}, "junit": {}}})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (0, "passed")


def test_failed_run_waits_the_recovery_window_unless_tests_already_failed(env, capsys):
    shard = [{"i": 1, "exit": 1, "duration_s": 1.0}]
    env.view({**env.done("failure"), "attempt": 1})
    env.gh_state({"artifact": {"summary": {"exit": 1, "run_attempt": 1, "shards": shard}, "junit": {}}})
    assert env.cirun(capsys)[0] == 1 and env.clock.polls == 0          # a real red result is final at once
    env.gh_state({"artifact": {"summary": {"exit": 1, "run_attempt": 1, "error": "prepare_failed", "shards": []}, "junit": {}}})
    code, out, _ = env.cirun(capsys)                                    # no result of its own: wait, then no_result
    assert (code, out["reason"]) == (75, "no_result") and env.clock.polls >= cirun.RERUN_WAIT_S // 15


def test_lost_shard_summary_waits_the_recovery_window(env, capsys):
    # exit 1, no error, but the shard list is empty: a shard lost to a spot interruption, not red tests
    env.view({**env.done("failure"), "attempt": 1})
    env.gh_state({"artifact": {"summary": {"exit": 1, "run_attempt": 1, "error": None, "shards": []}, "junit": {}}})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "no_result") and env.clock.polls >= cirun.RERUN_WAIT_S // 15


def test_shard_finishing_after_its_deadline_is_a_timeout_even_with_a_passing_summary(env, capsys):
    t0 = env.clock.now()
    job = {"name": "test (1)", "status": "completed", "startedAt": L.iso(t0), "completedAt": L.iso(t0 + __import__("datetime").timedelta(seconds=60 + 301))}
    env.view({**env.done("success"), "jobs": [job]})
    env.gh_state({"artifact": {"summary": {"exit": 0, "run_attempt": 1, "shards": [{"i": 1, "exit": 0, "duration_s": 1.0}]}, "junit": {}}})
    code, out, _ = env.cirun(capsys, "--timeout", "60")
    assert (code, out["reason"]) == (124, "timeout")


def inprog(env, started=True):
    t = L.iso(env.clock.now())
    job = {"name": "test (1)", "status": "in_progress" if started else "queued", "startedAt": t if started else "0001-01-01T00:00:00Z", "completedAt": None}
    return {"status": "in_progress", "conclusion": None, "createdAt": t, "jobs": [job]}


def test_timeout_cancels_the_run_and_cleans_up(env, capsys):
    env.view(inprog(env))
    code, out, _ = env.cirun(capsys, "--timeout", "60")
    assert (code, out["reason"]) == (124, "timeout")
    assert env.gh_state()["cancels"] == [out["run_id"]] and env.origin_refs() == []
    assert env.ledgers()[0]["status"] == "timeout"
    assert env.clock.polls >= 24          # 60 s test time + 300 s setup, polled every 15 s


def test_queue_wait_is_runner_unavailable_never_timeout(env, capsys):
    env.view(inprog(env, started=False))
    code, out, _ = env.cirun(capsys, "--timeout", "60")
    assert (code, out["reason"]) == (75, "runner_unavailable") and env.gh_state()["cancels"] and env.origin_refs() == []


def test_keyboard_interrupt_cancels_and_cleans_up(env, capsys):
    env.view(inprog(env))
    env.clock.interrupt_after = 2
    before = env.snap()
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (130, "interrupted")
    assert env.gh_state()["cancels"] == [out["run_id"]] and env.origin_refs() == [] and env.snap() == before
    assert env.ledgers()[0]["status"] == "interrupted"


def test_sigterm_without_superseded_is_an_interrupt(env, capsys):
    env.view(inprog(env))
    env.clock.on_poll = lambda n: os.kill(os.getpid(), signal.SIGTERM) if n == 1 else None
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (130, "interrupted") and env.origin_refs() == []


def mark_superseded(env, attempt_hint=None):
    led = env.ledgers()[0]
    L.Ledger(led["repo"], led["key"]).update(led["attempt"], superseded_by={"key": led["key"], "attempt": "99999999T000000Z-bbbbbb", "sha": "f" * 40})


def test_newer_attempt_marking_us_ends_in_exit_3(env, capsys):
    env.view(inprog(env))
    env.clock.on_poll = lambda n: mark_superseded(env) if n == 2 else None
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (3, "superseded") and out["superseded_by"]["attempt"].startswith("9999")
    assert env.gh_state()["cancels"] == [out["run_id"]] and env.origin_refs() == []
    assert env.ledgers()[0]["status"] == "superseded"


def test_sigterm_after_superseded_exits_3(env, capsys):
    env.view(inprog(env))
    def hook(n):
        mark_superseded(env)
        os.kill(os.getpid(), signal.SIGTERM)
    env.clock.on_poll = hook
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (3, "superseded") and env.origin_refs() == []


def plant(env, key, attempt, **kw):
    rec = {"key": key, "attempt": attempt, "target": "default", "repo": "acme/Widget", "toplevel": str(env.top), "pid": 99999999,
           "created": "2026-01-01T00:00:00Z", "deadline": "2026-01-01T00:20:00Z", "sha": None, "run_id": None, "status": "running",
           "superseded_by": None, "cleanup": None, "finished": None}
    rec.update(kw)
    led = L.Ledger("acme/Widget", key)
    led.dir.mkdir(parents=True, exist_ok=True)
    led._write(attempt, rec)
    return led


def test_supersede_by_key_cancels_the_older_live_attempt(env, capsys):
    older = "20200101T000000Z-aaaaaa"
    proc = subprocess.Popen(["sleep", "60"])
    try:
        led = plant(env, "plan1", older, pid=proc.pid, pid_start=L.proc_start(proc.pid), sha="e" * 40, run_id=555)
        env.gh_state({"runs": {"555": {"branch": f"cirun/plan1/{older}", "sha": "e" * 40, "status": "in_progress", "own_status": True}}})
        env.pass_run()
        code, out, _ = env.cirun(capsys, "--key", "plan1")
        assert code == 0
        assert led.read(older)["superseded_by"]["attempt"] == out["attempt"] and led.read(older)["status"] == "running"
        assert 555 in env.gh_state()["cancels"] and out["run_id"] not in env.gh_state()["cancels"]
        assert proc.wait(timeout=10) == -signal.SIGTERM
        assert led.read(out["attempt"])["superseded_by"] is None
    finally:
        proc.kill()


def test_older_attempt_never_marks_or_cancels_a_newer_one(env):
    newer = plant(env, "k9", "20991231T000000Z-cccccc", pid=os.getpid(), status="running", run_id=777)
    older_id = "20200101T000000Z-dddddd"
    newer._write(older_id, {"attempt": older_id, "status": "pushing", "pid": os.getpid()})
    assert newer.supersede_older(older_id, "a" * 40) == []
    assert newer.read("20991231T000000Z-cccccc")["superseded_by"] is None


def test_new_attempt_ids_sort_after_every_existing_one(env):
    led = L.Ledger("acme/Widget", "k8")
    soon = env.clock.now()
    future = (soon + __import__("datetime").timedelta(seconds=3)).strftime("%Y%m%dT%H%M%SZ") + "-ffffff"
    plant(env, "k8", future, status="passed")
    assert led.new_attempt({"key": "k8"}) > future and env.clock.now() >= soon


def plant_newer_on_poll(env, key, status, push=False):
    def hook(n):
        if n == 1:
            mine = env.ledgers()[0]["attempt"]
            newer = mine.split("-")[0][:3] + "9" + mine.split("-")[0][4:] + "-eeeeee"   # a later year: sorts after ours
            plant(env, key, newer, pid=os.getpid(), status=status, cleanup="not_needed" if status in L.TERMINAL else None)
            if push:
                sh(env.top, "git", "push", "-q", "origin", f"HEAD:refs/heads/cirun/{key}/{newer}")
    env.clock.on_poll = hook


@pytest.mark.parametrize("newer_status,push,expect", [
    (None, False, (75, "cancelled_external")),            # nobody newer: someone cancelled it by hand
    ("pushing", False, (75, "cancelled_external")),       # AF1 item 8: a newer attempt that never pushed did not cancel us
    ("passed", False, (75, "cancelled_external")),        # finished without a push (cleanup not_needed)
    ("dispatched", False, (3, "superseded")),
    ("pushing", True, (3, "superseded")),                 # its ref is on origin
])
def test_cancelled_run_is_superseded_only_when_a_newer_attempt_really_ran(env, capsys, newer_status, push, expect):
    env.view(inprog(env), env.done("cancelled"))
    if newer_status:
        plant_newer_on_poll(env, "kx", newer_status, push)
    code, out, _ = env.cirun(capsys, "--key", "kx")
    assert (code, out["reason"]) == expect
    assert [r for r in env.origin_refs() if f"cirun/kx/{out['attempt']}" in r] == []


def test_refused_push_is_75_with_the_hooks_last_20_lines(env, capsys):
    hook = env.top / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\nfor i in $(seq 1 40); do echo HOOKLINE-$i; done\nexit 1\n")
    hook.chmod(0o755)
    code, out, err = env.cirun(capsys)
    shown = [x for x in err.splitlines() if x.startswith("HOOKLINE")]
    assert (code, out["reason"], out["cleanup"]) == (75, "push_refused", "not_needed")
    assert shown[-1] == "HOOKLINE-40" and "HOOKLINE-1" not in shown and 0 < len(shown) <= 20
    assert env.origin_refs() == [] and "workflow" not in [c[0] for c in env.log()]
    assert env.ledgers()[0]["status"] == "unavailable"


@pytest.mark.parametrize("seq_kw,expect", [
    (dict(error="bad_input"), (2, "bad_input")),
    (dict(sha="0" * 40), (75, "sha_mismatch")),
    (dict(attempt="20200101T000000Z-aaaaaa"), (75, "sha_mismatch")),
    (dict(shards=[]), (75, "no_result")),
])
def test_result_checks_map_to_exit_codes_and_still_clean_up(env, capsys, seq_kw, expect):
    env.pass_run()
    art = env.gh_state()["artifact"]
    art["summary"].update(seq_kw)
    env.gh_state({"artifact": art})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == expect and env.origin_refs() == [] and env.ledgers()[0]["cleanup"] == "done"


def run_summarize(tmp, shard_result, run_attempt, ok="true", shards=(), junit=None):
    """Run the summary script of cirun.yml on a fake artifact tree; returns summary.json."""
    import json
    import sys
    wf = L.load_yaml(Path(__file__).with_name("cirun_template.yml").read_text())
    code = wf["env"]["PY_SUMMARY"]
    for i, attempt, exit_ in shards:
        d = tmp / "in" / f"shard-{i}-{attempt}"
        d.mkdir(parents=True)
        (d / f"shard-{i}.json").write_text(json.dumps({"i": i, "exit": exit_, "duration_s": 1.0, "run_attempt": attempt}))
        if junit is not None:
            (d / f"junit-{i}.xml").write_text(junit)
    env = {"RUNNER_TEMP": str(tmp), "OK": ok, "I_ATTEMPT": "A", "I_SHARDS": str(max([s[0] for s in shards], default=1)), "SHA": "s" * 40,
           "RUN_ATTEMPT": str(run_attempt), "SHARD_RESULT": shard_result, "PATH": os.environ["PATH"]}
    subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True)
    return json.loads((tmp / "out" / "summary.json").read_text())


def test_summary_never_stamps_an_older_attempts_shard_with_the_new_run_attempt(tmp_path):
    # attempt 1 left a passing shard result; in attempt 2 the shard job failed (no new result): that is a missing shard, not a pass
    s = run_summarize(tmp_path, "failure", 2, shards=[(1, 1, 0)])
    assert s["shards"] == [] and s["run_attempt"] == 2
    with pytest.raises(L.Fail) as e:
        L.check_result(__import__("shutil").copytree(tmp_path / "out", tmp_path / "res"), 1, "none", "s" * 40, "A", 2)
    assert (e.value.code, e.value.reason) == (75, "no_result")
    # a shard job GitHub carried forward from attempt 1 (every shard job succeeded) keeps its result
    s = run_summarize(tmp_path / "b", "success", 2, shards=[(1, 1, 0)])
    assert [x["exit"] for x in s["shards"]] == [0] and s["exit"] == 0


def test_summary_of_a_dead_prepare_job_is_no_result_not_bad_input(tmp_path):
    s = run_summarize(tmp_path, "skipped", 1, ok="")
    assert (s["error"], s["shards"]) == ("prepare_failed", [])
    with pytest.raises(L.Fail) as e:
        L.check_result(__import__("shutil").copytree(tmp_path / "out", tmp_path / "res"), 1, "none", "s" * 40, "A", 1)
    assert (e.value.code, e.value.reason) == (75, "no_result")
    assert run_summarize(tmp_path / "b", "skipped", 1, ok="false")["error"] == "bad_input"


def test_truncated_junit_keeps_the_shard_exit_and_lists_the_shard(tmp_path):
    s = run_summarize(tmp_path, "success", 1, shards=[(1, 1, 1)], junit="<testsuites><testcase classname=")
    assert (s["exit"], s["no_report"]) == (1, [1])
    code, failed, no_report, _, _ = L.check_result(__import__("shutil").copytree(tmp_path / "out", tmp_path / "res"), 1, "pytest", "s" * 40, "A", 1)
    assert (code, failed, no_report) == (1, [], [1])
    s = run_summarize(tmp_path / "b", "success", 1, shards=[(1, 1, 0)], junit="<testsuites><testcase classname=")
    with pytest.raises(L.Fail) as e:       # a passing pytest shard needs a readable JUnit
        L.check_result(__import__("shutil").copytree(tmp_path / "b/out", tmp_path / "b/res"), 1, "pytest", "s" * 40, "A", 1)
    assert e.value.reason == "no_result"


def test_missing_artifact_is_no_result(env, capsys):
    env.view(env.done())
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "no_result") and env.origin_refs() == []


def test_dispatch_404_and_lost_run_are_75_and_leave_no_ref(env, capsys):
    env.gh_state({"dispatch": "404"})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "workflow_missing", "done") and env.origin_refs() == []
    env.gh_state({"dispatch": None, "lost": True})
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "dispatch_lost") and env.origin_refs() == []


def test_edited_or_absent_workflow_is_refused_before_any_push(env, capsys):
    env.write(".github/workflows/cirun.yml", "on: workflow_dispatch\njobs: {x: {}}\n")
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "workflow_modified", "not_needed") and env.origin_refs() == []
    sh(env.top, "git", "checkout", "--", ".github")
    env.write(".claude/cirun-targets.json", '{"version":1,"workflow":"nope.yml","targets":{"default":{"argv":["x"]}}}')
    assert env.cirun(capsys)[1]["reason"] == "workflow_missing"


def test_older_main_workflow_blob_is_accepted_but_side_branch_and_git_failure_refuse(env, capsys, monkeypatch):
    wf = ".github/workflows/cirun.yml"
    v1 = (env.top / wf).read_text()
    env.write(wf, v1 + "# v2\n")                                  # main moves on: v1 is now an older main blob
    sh(env.top, "git", "commit", "-q", "-am", "v2")
    sh(env.top, "git", "push", "-q", "origin", "main")
    sh(env.top, "git", "checkout", "-q", "-b", "side")
    env.write(wf, v1 + "# side only\n")
    sh(env.top, "git", "commit", "-q", "-am", "side")
    sh(env.top, "git", "push", "-q", "origin", "side")
    sh(env.top, "git", "checkout", "-q", "main")
    env.write(wf, v1)                                            # a branch cut before v2 still carries v1
    env.pass_run()
    code, out, _ = env.cirun(capsys)
    assert code == 0 and env.origin_refs() == []
    env.write(wf, v1 + "# side only\n")                          # on a side branch, not on main: refused
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "workflow_modified") and env.origin_refs() == []
    env.write(wf, v1)
    import cirun_judge
    with monkeypatch.context() as m:                             # a withdrawn main version never judges again
        m.setattr(cirun_judge, "REVOKED", frozenset({sh(env.top, "git", "hash-object", wf)}))
        code, out, _ = env.cirun(capsys)
        assert (code, out["reason"]) == (75, "workflow_modified") and env.origin_refs() == []
        env.write(wf, v1 + "# v2\n")                             # also when it is main's current version
        m.setattr(cirun_judge, "REVOKED", frozenset({sh(env.top, "git", "hash-object", wf)}))
        code, out, _ = env.cirun(capsys)
        assert (code, out["reason"]) == (75, "workflow_modified") and env.origin_refs() == []
    env.write(wf, v1)
    real = L.run
    monkeypatch.setattr(L, "run", lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 128, "", "boom") if cmd[:2] == ["git", "log"] else real(cmd, *a, **k))
    code, out, _ = env.cirun(capsys)                             # history unreadable: refused, never accepted
    assert (code, out["reason"]) == (75, "workflow_modified") and env.origin_refs() == []


@pytest.mark.parametrize("name", ["ci.yml", "verificação.yml"])       # git quotes the second name without -z
def test_workflow_that_fires_on_our_push_is_refused(env, capsys, name):
    env.write(f".github/workflows/{name}", "on: [push]\njobs: {}\n")
    sh(env.top, "git", "add", ".github")
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "push_triggers_workflow") and env.origin_refs() == [] and "workflow" not in [c[0] for c in env.log()]


def test_secret_scan_hit_and_missing_scanner(env, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_GITLEAKS_RC", "1")
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "secret_in_snapshot") and env.origin_refs() == []
    os.unlink(env.bin / "gitleaks")
    monkeypatch.setenv("PATH", str(env.bin))  # Keep the fake gh and Git, exclude any system scanner.
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (75, "scanner_missing") and env.origin_refs() == []
    env.write("u.txt", "x\n")
    code, out, _ = env.cirun(capsys, "--include-untracked")
    assert (code, out["reason"]) == (2, "untracked_needs_scanner") and env.origin_refs() == []


def test_public_repo_dirty_tree_is_refused_and_clean_tree_uses_head(env, capsys):
    env.gh_state({"visibility": "public"})
    env.write("a.txt", "dirty\n")
    code, out, err = env.cirun(capsys)
    assert (code, out["reason"], out["sha"]) == (75, "public_dirty", None) and "uncommitted" in err
    assert env.origin_refs() == [] and "workflow" not in [c[0] for c in env.log()] and env.ledgers()[-1]["sha"] is None
    sh(env.top, "git", "checkout", "--", "a.txt")
    env.pass_run()
    code, out, _ = env.cirun(capsys)
    assert code == 0 and out["sha"] == sh(env.top, "git", "rev-parse", "HEAD")


def test_public_hint_in_the_target_file_counts_even_if_github_says_private(env, capsys):
    env.write(".claude/cirun-targets.json", __import__("json").dumps({**TARGETS, "public": True}))
    sh(env.top, "git", "commit", "-q", "-am", "public hint")
    env.write("a.txt", "dirty\n")
    assert env.cirun(capsys)[1]["reason"] == "public_dirty"


@pytest.mark.parametrize("setup", [
    ["git", "config", "--add", "remote.origin.pushurl", "https://github.com/acme/Widget.git"],  # two push URLs after the next add
    ["git", "config", "remote.origin.pushurl", "https://github.com/acme/other.git"],            # push slug differs from fetch slug
    ["git", "remote", "set-url", "origin", "https://gitlab.com/acme/Widget.git"],               # not github.com
])
def test_origin_must_resolve_to_one_github_slug(env, capsys, setup):
    if "--add" in setup:
        sh(env.top, "git", "config", "--add", "remote.origin.pushurl", "https://github.com/acme/second.git")
    sh(env.top, *setup)
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (2, "ambiguous_remote") and env.origin_refs() == [] and env.ledgers() == []


def test_bad_target_file_or_target_name_is_exit_2_before_any_push(env, capsys):
    code, out, _ = env.cirun(capsys, "--target", "nope")
    assert (code, out["reason"]) == (2, "bad_target_file") and env.origin_refs() == []
    env.write(".claude/cirun-targets.json", "{not json")
    assert env.cirun(capsys)[1]["reason"] == "bad_target_file"


@pytest.mark.parametrize("t, ok", [
    ({"shards": 4, "report": "none"}, False),                                   # nobody splits it
    ({"shards": 4, "report": "none", "sharded_by": "script"}, True),            # its own script splits it (I_SHARD, I_SHARDS)
    ({"shards": 4, "report": "pytest"}, True),
    ({"shards": 4, "report": "pytest", "sharded_by": "script"}, False),         # pytest-split args would be appended too
    ({"shards": 1, "sharded_by": "x"}, False),
])
def test_a_sharded_target_names_who_splits_it(t, ok):
    text = json.dumps({"version": 1, "targets": {"t": {"argv": ["x"], **t}}})
    if ok:
        assert L.check_targets(text, "t")[2]["shards"] == t["shards"]
    else:
        with pytest.raises(L.Fail) as e:
            L.check_targets(text, "t")
        assert e.value.code == 2


@pytest.mark.parametrize("argv", [["--key", "a/b"], ["--key", "a.b"], ["--timeout", "59"], ["--timeout", "9999"], ["--target", "x y"]])
def test_bad_command_line_is_exit_2(env, capsys, argv):
    with pytest.raises(SystemExit) as e:
        cirun.main(["--repo", str(env.top), *argv])
    assert e.value.code == 2 and "cirun: 2 usage" in capsys.readouterr().err and env.ledgers() == []


def test_internal_crash_is_exit_70_and_still_cleans_up(env, capsys, monkeypatch):
    env.pass_run()
    monkeypatch.setattr(cirun, "verdict", lambda *a: 1 / 0)
    code, out, err = env.cirun(capsys)
    assert (code, out["reason"]) == (70, "internal") and "ZeroDivisionError" in err and env.origin_refs() == []
    assert env.ledgers()[0]["status"] == "error"


def run_shard(tmp, script, report="none", sabotage=None, timeout="60"):
    """Run the shard step's embedded script from cirun.yml on a planted command; returns shard-1.json."""
    import json
    import sys
    wf = L.load_yaml(Path(__file__).with_name("cirun_template.yml").read_text())
    step = next(s for s in wf["jobs"]["shard"]["steps"] if s.get("name") == "Run the target")
    code = step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    if sabotage:  # (old, new): make one line of the embedded script fail, to probe how it fails
        assert sabotage[0] in code
        code = code.replace(*sabotage)
    (tmp / ".claude").mkdir(exist_ok=True)
    (tmp / ".claude/cirun-targets.json").write_text(json.dumps({"targets": {"t": {"argv": ["bash", "-c", script], "report": report}}}))
    env = {"RUNNER_TEMP": str(tmp), "I_TARGET": "t", "I_ARGS": "[]", "I_SHARDS": "1", "I_SHARD": "1", "I_TIMEOUT": timeout, "GITHUB_RUN_ATTEMPT": "1", "PATH": os.environ["PATH"]}
    subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp, check=True, capture_output=True, timeout=60)
    return json.loads((tmp / "out/shard-1.json").read_text())


def test_the_shard_stops_a_command_at_its_own_limit(tmp_path):
    # the job limit is one fixed number since 2026-12-25; the step stops at `timeout` + 540 s, here 1 s
    s = run_shard(tmp_path, "echo started; exec sleep 50", timeout="-539")
    assert s["exit"] == 124 and s["duration_s"] < 40 and "started" in s["excerpt"]


def test_a_red_test_target_names_its_failed_tests_and_a_gate_failure_shows_its_lines(tmp_path):
    # a planted pytest-style failure: before this change shard-1.json held only exit and the run returned failed == []
    s = run_shard(tmp_path, "echo 'FAILED tests/test_x.py::test_y - assert 1 == 2'; echo 'ERROR tests/test_z.py - ImportError'; exit 1")
    assert s["exit"] == 1 and s["failed"] == ["tests/test_x.py::test_y", "tests/test_z.py"]
    # a planted non-test failure: GATE_RESULT line with a control character, plus a huge log line and a flood of lines
    (tmp_path / "b").mkdir()
    s = run_shard(tmp_path / "b", "printf 'GATE_RESULT=fail failed=lint-size \\033[31mred\\n'; printf 'FAILED: lint-size %05000d\\n' 0; "
                  "for i in $(seq 500); do echo \"FAILED: x$i\"; done; exit 3")
    assert s["exit"] == 3 and s["failed"] == [] and s["excerpt"].startswith("GATE_RESULT=fail failed=lint-size red")  # colour codes are removed, not turned into '?'
    assert len(s["excerpt"]) <= 4000 and "\x1b" not in s["excerpt"]
    # a pass keeps nothing, and the exit code is the command's own
    (tmp_path / "c").mkdir()
    s = run_shard(tmp_path / "c", "echo 'FAILED tests/test_x.py::test_y'; exit 0")
    assert s["exit"] == 0 and "excerpt" not in s and "failed" not in s
    # a background child that still holds the output must not cost the verdict; a late GATE_RESULT survives a flood
    (tmp_path / "d").mkdir()
    s = run_shard(tmp_path / "d", "(while sleep 0.01; do echo FAILED: late; done) & sleep 60 & for i in $(seq 500); do echo \"FAILED: x$i\"; done; echo GATE_RESULT=late; exit 4")
    assert s["exit"] == 4 and s["duration_s"] < 45 and s["excerpt"].startswith("GATE_RESULT=late")
    # an unfinished last line with a background child holding the pipe open must still reach the excerpt
    (tmp_path / "part").mkdir()
    s = run_shard(tmp_path / "part", "printf 'boom cause'; sleep 25 & exit 3")
    assert s["exit"] == 3 and "boom cause" in s["excerpt"]
    # one very long line must not stall the reader: the id pattern took 178 s on this line before it was bounded
    (tmp_path / "long").mkdir()
    s = run_shard(tmp_path / "long", "python3 -c 'print(\"FAILED \" + \"a::\" * 60000 + \"[\")'; exit 5")
    assert s["exit"] == 5 and len(s["excerpt"]) <= 4000
    # a repeated error that is also the last line survives, and a red run is never without a text
    (tmp_path / "rep").mkdir()
    s = run_shard(tmp_path / "rep", "for i in $(seq 12); do echo 'Error: refused'; for j in 1 2 3 4 5; do printf \"trace $i $j %0150d\\n\" 0; done; done; echo 'Error: refused'; exit 3")
    assert s["excerpt"].splitlines()[-1] == "Error: refused"
    (tmp_path / "quiet").mkdir()
    assert run_shard(tmp_path / "quiet", "exit 3")["excerpt"] == "no complete output line; exit 3"
    (tmp_path / "gone").mkdir()
    s = run_shard(tmp_path / "gone", "true", sabotage=('argv = list(cfg["argv"])', 'argv = ["no-such-program"]'))
    assert s["exit"] == 127 and s["excerpt"].startswith("could not start:")
    # 250 pytest log records before the real failure: the id and the final FAILED line survive (the old code kept the FIRST 200 lines)
    noise = 'for i in $(seq 250); do echo "ERROR    app:test_a.py:4 expected error path $i"; done; '
    (tmp_path / "e").mkdir()
    s = run_shard(tmp_path / "e", noise + "echo 'FAILED test_a.py::test_real_failure - assert 1 == 2'; echo '1 failed, 1 passed'; exit 1")
    assert s["failed"] == ["test_a.py::test_real_failure"] and len(s["excerpt"]) <= 4000
    assert s["excerpt"].splitlines().count("FAILED test_a.py::test_real_failure - assert 1 == 2") == 1  # once: the tail does not repeat it
    # noise AFTER the summary cannot push the ids out
    (tmp_path / "f").mkdir()
    s = run_shard(tmp_path / "f", "echo 'FAILED test_a.py::test_real_failure - x'; " + noise.replace("250", "500") + "exit 1")
    assert s["failed"] == ["test_a.py::test_real_failure"]
    # the real formats of the session gate, make check and an exit 127: kept whatever their format, none twice
    gate_out = ("echo '[session-quality-gate] FAILED: shell-syntax - scripts/x.sh'; echo 'bad.sh: line 3: syntax error'; "
                "echo 'GATE_RESULT=fail checks_run=0 failed=shell-syntax detail=shell-syntax=FAIL'; exit 1")
    check_out = "echo 'ruff: 3 errors'; echo 'make[1]: *** [Makefile:30: lint] Error 1'; exit 2"
    ids30 = "for i in $(seq 30); do echo \"FAILEDID pytest-scripts scripts/test_a.py::t$i - x\"; done; "
    for name, script in (("h", gate_out), ("i", check_out), ("j", "no_such_command_xyz"), ("k", ids30 + "exit 1")):
        (tmp_path / name).mkdir()
        s = run_shard(tmp_path / name, script)
        text = s["excerpt"]
        assert len(text) <= 4000 and len(text.splitlines()) == len(set(text.splitlines())), (name, text)
        if name == "h":
            assert text.splitlines()[0].startswith("GATE_RESULT=") and "[session-quality-gate] FAILED: shell-syntax - scripts/x.sh" in text
            assert "bad.sh: line 3: syntax error" in text and s["failed"] == []
        if name == "i":
            assert "Error 1" in text and "ruff: 3 errors" in text and s["failed"] == []
        if name == "j":
            assert s["exit"] == 127 and "no_such_command_xyz" in text
        if name == "k":
            assert s["failed"] == [f"scripts/test_a.py::t{n}" for n in range(1, 31)]
    # a real pytest run, with and without colour: the complete id of a parametrized test with spaces, and the failure lines
    import sys
    for name, color in (("p1", "yes"), ("p2", "no")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "test_p.py").write_text("import pytest\n@pytest.mark.parametrize('v', ['a b', 'c'])\ndef test_t(v):\n    assert v == 'c'\n")
        s = run_shard(tmp_path / name, f"{sys.executable} -m pytest -p no:cacheprovider -q -rf --color={color} test_p.py")
        assert s["exit"] == 1 and s["failed"] == ["test_p.py::test_t[a b]"], s
        assert "FAILED test_p.py::test_t[a b] - " in s["excerpt"] and "\x1b" not in s["excerpt"]
    # brackets and spaces inside a parameter keep the whole id, with and without a failure message after it
    (tmp_path / "br").mkdir()
    (tmp_path / "br" / "test_b.py").write_text("import pytest\n@pytest.mark.parametrize('v', ['expected [value] from matrix', 'expected [value]', 'ok'])\ndef test_x(v):\n    assert v == 'ok'\n")
    s = run_shard(tmp_path / "br", f"{sys.executable} -m pytest -p no:cacheprovider -q -rf --color=no test_b.py")
    assert s["failed"] == ["test_b.py::test_x[expected [value] from matrix]", "test_b.py::test_x[expected [value]]"], s
    (tmp_path / "br2").mkdir()
    s = run_shard(tmp_path / "br2", "echo 'FAILED t.py::test_x[a [b] c]'; echo 'FAILED t.py::test_y[a] - E: x [z]'; echo 'ERROR t.py::test_q[bad'; exit 1")
    assert s["failed"] == ["t.py::test_x[a [b] c]", "t.py::test_y[a]"], s
    # an id seen again moves to the end: it is not lost when 200 newer ids follow
    (tmp_path / "m").mkdir()
    s = run_shard(tmp_path / "m", "echo 'FAILED t.py::first'; for i in $(seq 199); do echo \"FAILED t.py::n$i\"; done; echo 'FAILED t.py::first'; "
                  "echo 'FAILED t.py::last'; exit 1")
    assert s["failed"][-2:] == ["t.py::first", "t.py::last"] and len(s["failed"]) == 200
    # a reader thread that dies must not leave the child blocked on a full pipe for ever (the 60 s timeout in run_shard is the probe)
    (tmp_path / "g").mkdir()
    s = run_shard(tmp_path / "g", "yes GATE_RESULT=x", sabotage=("gate.append(text)", "raise RuntimeError('reader died')"))
    assert s["exit"] != 0 and s["duration_s"] < 45


def test_a_missing_shard_never_turns_a_recorded_failure_into_lane_unavailable(tmp_path):
    import json
    shards = [{"i": i, "exit": int(i == 1), "failed": [], "excerpt": ""} for i in (1, 2, 3)]   # shard 4 lost its machine
    (tmp_path / "summary.json").write_text(json.dumps({"sha": "s", "attempt": "a", "error": None, "shards": shards}))
    assert L.check_result(tmp_path, 4, "none", "s", "a")[0] == 1
    assert L.check_result(tmp_path, 4, "pytest", "s", "a")[0] == 1   # passing shards without JUnit do not hide it either
    shards[0]["exit"] = 0   # no failure recorded: a missing shard is still no result
    (tmp_path / "summary.json").write_text(json.dumps({"sha": "s", "attempt": "a", "error": None, "shards": shards}))
    with pytest.raises(L.Fail) as e:
        L.check_result(tmp_path, 4, "none", "s", "a")
    assert (e.value.code, e.value.reason) == (75, "no_result")


def test_check_result_returns_the_ids_and_a_cleaned_capped_excerpt(tmp_path):
    import json
    shard = {"i": 1, "exit": 1, "duration_s": 1.0, "failed": ["tests/a.py::t", "bad\x1b[2Jid"], "excerpt": "GATE_RESULT=fail\x07 " + "y" * 9000}
    (tmp_path / "summary.json").write_text(json.dumps({"sha": "s", "attempt": "a", "error": None, "shards": [shard]}))
    code, failed, _, shards, _ = L.check_result(tmp_path, 1, "none", "s", "a")
    text = L.shard_log(shards)[1]
    assert code == 1 and failed == ["bad?[2Jid", "tests/a.py::t"]
    assert "\x07" not in text and len(text) <= 4000 and "GATE_RESULT=fail?" in text
    # several shards, each with 300 noise lines before its real failure: every shard keeps its own last line and its verdict line
    noisy = "GATE_RESULT=g{i}\n" + "\n".join("ERROR    app:x.py:4 noise %d" % n for n in range(300)) + "\nFAILED tests/a.py::real{i}"
    shards = [{"i": i, "exit": 1, "failed": [], "excerpt": noisy.format(i=i)} for i in (1, 2, 3)]
    text = L.shard_log(shards)[1]
    assert len(text) <= 4000 and all(f"shard {i}:\nGATE_RESULT=g{i}" in text and f"FAILED tests/a.py::real{i}" in text for i in (1, 2, 3))


def test_a_red_report_none_run_prints_the_ids_and_the_log_lines_and_returns_them_in_json(env, capsys):
    env.pass_run(exit_codes=[1], shard_extra={"failed": ["tests/test_x.py::test_y"], "excerpt": "GATE_RESULT=fail failed=lint-size"})
    capsys.readouterr()
    code, out, _ = env.cirun(capsys)
    assert (code, out["reason"]) == (1, "tests_failed")
    assert out["failed"] == ["tests/test_x.py::test_y"] and "GATE_RESULT=fail failed=lint-size" in out["excerpt"]
    env.pass_run(exit_codes=[0])   # a pass carries no excerpt
    code, out, _ = env.cirun(capsys)
    assert (code, out["excerpt"]) == (0, "")


def test_the_snapshot_holds_a_same_size_edit_made_in_the_second_of_the_index_write(tmp_path):
    g = lambda *a: L.git(str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a)  # noqa: E731
    g("init", "-q")
    g("config", "core.trustctime", "false")   # ctime cannot be set back; the mtimes below stand for one second
    f, then = tmp_path / "a.py", 1_700_000_000
    f.write_text("X = 1\n")
    os.utime(f, (then, then))
    g("add", "a.py")
    g("commit", "-qm", "i")
    os.utime(tmp_path / ".git/index", (then, then))
    f.write_text("X = 2\n")
    os.utime(f, (then, then))
    assert g("show", L.snapshot(str(tmp_path), "k", "20261202T000000Z-aaaaaa", True) + ":a.py") == "X = 2"


def test_dispatch_lookup_retries_transient_network_errors(monkeypatch):
    import types
    import cirun
    st = types.SimpleNamespace(slug="o/r", ref="cirun/k/a", sha="s" * 40, workflow="cirun.yml", errors=[])
    calls = []

    def flaky_lookup(*_a):
        calls.append(1)
        if len(calls) < 3:
            raise L.Fail(75, "network", "gh returned non-JSON")
        return {"databaseId": 42, "url": "https://gh/42"}

    monkeypatch.setattr(cirun, "lookup_run", flaky_lookup)
    monkeypatch.setattr(L, "sleep", lambda _s: None)
    assert cirun._find_dispatched_run(st) == {"databaseId": 42, "url": "https://gh/42"}
    assert len(calls) == 3

    # A login error gets the same tries (owner decision) and then stands; another reason stands at once.
    for reason, tries in (("auth", 9), ("workflow_missing", 1)):
        calls.clear()
        monkeypatch.setattr(cirun, "lookup_run", lambda *_a, r=reason: calls.append(1) or (_ for _ in ()).throw(L.Fail(75, r, "bad token")))
        with pytest.raises(L.Fail) as e:
            cirun._find_dispatched_run(st)
        assert (e.value.reason, len(calls)) == (reason, tries)


def test_download_result_retries_transient_gh_failure(monkeypatch, tmp_path):
    import types
    import cirun
    st = types.SimpleNamespace(run_id=99, slug="o/r")
    calls = []

    def flaky_gh(*_a, **_kw):
        calls.append(1)
        return subprocess.CompletedProcess(["gh"], 0 if len(calls) == 2 else 1, "", "tls timeout")

    monkeypatch.setattr(cirun, "gh", flaky_gh)
    monkeypatch.setattr(L, "sleep", lambda _s: None)
    cirun._download_result(st, str(tmp_path))
    assert len(calls) == 2


def test_json_includes_duration_source_and_passed(env, capsys):
    env.pass_run(shards=2, exit_codes=[0, 0], junit={"1": [], "2": []}, duration_s=12.5)
    code, out, _ = env.cirun(capsys, "--target", "unit")
    assert (code, out["duration_source"], out["duration_s"], out["passed"]) == (0, "runner", 12.5, 2)

    env.pass_run(exit_codes=[0], duration_s=7.0)
    code, out, _ = env.cirun(capsys, "--target", "default")
    assert (code, out["duration_source"], out["duration_s"], out["passed"]) == (0, "runner", 7.0, None)

    env.gh_state({"dispatch": "404"})
    code, out, _ = env.cirun(capsys, "--target", "default")
    assert (code, out["duration_source"], out["passed"]) == (75, "client", None)


def test_junit_passed_ignores_failed_error_and_skipped(tmp_path):
    (tmp_path / "junit-1.xml").write_text(
        '<testsuites><testsuite tests="4">'
        '<testcase classname="t" name="ok1"/>'
        '<testcase classname="t" name="ok2"/>'
        '<testcase classname="t" name="bad"><failure message="x"/></testcase>'
        '<testcase classname="t" name="err"><error message="y"/></testcase>'
        '<testcase classname="t" name="sk"><skipped message="z"/></testcase>'
        '</testsuite></testsuites>'
    )
    assert cirun.R.junit_passed(str(tmp_path), [{"i": 1}]) == 2


