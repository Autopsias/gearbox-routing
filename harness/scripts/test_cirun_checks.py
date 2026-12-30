"""cirun pure checks (YAML triggers, target file, result parsing, clocks) and the 24-hour sweep."""
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

import cirun
import cirun_lib as L
from cirun_testkit import Env, TARGETS, sh
from test_cirun import plant

REF = "cirun/k1/20261201T000000Z-aaaaaa"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


@pytest.mark.parametrize("on,fires", [
    ("on: push", True),
    ("on: [push, pull_request]", True),                                   # list form
    ("on: [workflow_dispatch]", False),
    ("on: workflow_dispatch", False),
    ("on:\n  workflow_dispatch:\n  pull_request:", False),
    ("on:\n  push:", True),                                               # push with no filters
    ("on:\n  push:\n    branches: [main, master]", False),
    ("on:\n  push:\n    branches: ['**']", True),
    ("on:\n  push:\n    branches: ['cirun/**']", True),
    ("on:\n  push:\n    branches: ['cirun/*']", False),                  # * stops at a slash
    ("on:\n  push:\n    branches: ['*']", False),
    ("on:\n  push:\n    branches: ['**', '!cirun/**']", False),
    ("on:\n  push:\n    branches-ignore: ['cirun/**']", False),
    ("on:\n  push:\n    branches-ignore: [main]", True),
    ("on:\n  push:\n    tags: ['v*']", False),                           # tag filters only
    ("on:\n  push:\n    tags: ['v*']\n    branches: ['cirun/**']", True),
    ("on:\n  push:\n    branches: [main]\n    paths: ['a/**']", False),
    ("on:\n  push:\n    paths: ['a/**']", True),                         # paths count as matching
    ("on: [create]", True),
    ("on:\n  delete:", True),
    ("on:\n  push:\n    branches: ['cirun/[a-z]*/**']", True),
    ("jobs: {}", False),
])
def test_workflow_push_trigger_check_is_yaml_aware(on, fires):
    assert L.workflow_fires_on_push(on + "\njobs: {}\n", REF) is fires


def test_unparseable_workflow_is_an_error_not_a_pass():
    with pytest.raises(Exception):
        L.workflow_fires_on_push("on: [unclosed\n", REF)


def test_gh_glob_rules():
    assert L.gh_glob("cirun/**", REF) and not L.gh_glob("cirun/*", REF)
    assert L.gh_glob("cirun/k1?/**", REF) and L.gh_glob("cirun/k1?/**", "cirun/k/x")   # ? = zero or one of the preceding char
    assert L.gh_glob("cirun/k+1/**", "cirun/kkk1/x") and not L.gh_glob("cirun/k+1/**", "cirun/1/x")


@pytest.mark.parametrize("url,slug", [
    ("https://github.com/acme-org/example-repo.git", "acme-org/example-repo"), ("git@github.com:acme-org/example-repo.git", "acme-org/example-repo"),
    ("ssh://git@github.com/o/r", "o/r"), ("https://x-token@github.com/o/r.git", "o/r"), ("https://gitlab.com/o/r.git", None),
    ("/tmp/local.git", None), ("https://github.com/o", None)])
def test_slug_parsing(url, slug):
    assert L.parse_slug(url) == slug


def test_run_identity_is_slug_plus_lowercased_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVRUN_STATE_DIR", str(tmp_path))
    a, b = L.Ledger("Acme/Widget", "KeyA"), L.Ledger("acme/widget", "keya")
    assert a.dir == b.dir and a.dir.parts[-2:] == ("acme__widget", "keya")
    assert L.Ledger("acme/other", "keya").dir != a.dir


def good(**kw):
    t = {"argv": ["make", "test"]}
    t.update(kw)
    return json.dumps({"version": 1, "targets": {"default": t}})


@pytest.mark.parametrize("text", [
    "x", "[]", json.dumps({"version": 2, "targets": {"default": {"argv": ["a"]}}}), json.dumps({"version": 1, "targets": {}}),
    good(argv=[]), good(argv="make"), good(cwd="/abs"), good(cwd="../up"), good(cwd="a/../../b"), good(shards=9), good(shards=0), good(shards=True),
    good(shards=2), good(shards=2, report="none"), good(timeout=59), good(timeout=7201), good(report="junit"),
    json.dumps({"version": 1, "public": "yes", "targets": {"default": {"argv": ["a"]}}}),
    json.dumps({"version": 1, "workflow": "../x.yml", "targets": {"default": {"argv": ["a"]}}}),
    json.dumps({"version": 1, "targets": {"bad name": {"argv": ["a"]}}})])
def test_bad_target_files_are_rejected(text):
    with pytest.raises(L.Fail) as e:
        L.check_targets(text, "default")
    assert (e.value.code, e.value.reason) == (2, "bad_target_file")


def test_good_target_file_gets_defaults():
    assert L.check_targets(good(), "default") == ("cirun.yml", False, {"argv": ["make", "test"], "cwd": ".", "shards": 1, "timeout": 1800, "report": "none"})
    assert L.check_targets(json.dumps(TARGETS), "unit")[2]["shards"] == 2


def write_result(d, summary, junit=None):
    (d / "summary.json").write_text(json.dumps(summary))
    for i, body in (junit or {}).items():
        (d / f"junit-{i}.xml").write_text(body)


FAIL_XML = '<testsuites><testsuite><testcase classname="m.A" name="test_x"><failure/></testcase><testcase classname="m.A" name="test_x"><error/></testcase><testcase classname="m.B" name="test_ok"/></testsuite></testsuites>'


def summ(*exits, **kw):
    return {"sha": "s", "attempt": "a", "error": None, "duration_s": 3.0, "shards": [{"i": i + 1, "exit": e} for i, e in enumerate(exits)], **kw}


def test_failed_ids_are_sorted_unique_and_exit_comes_from_shards(tmp_path):
    write_result(tmp_path, summ(1, 0, exit=0), {1: FAIL_XML, 2: "<testsuite/>"})
    assert L.check_result(tmp_path, 2, "pytest", "s", "a")[:3] == (1, ["m.A::test_x"], [])


def test_failed_shard_without_junit_is_listed_and_still_red(tmp_path):
    write_result(tmp_path, summ(1, 0), {2: "<testsuite/>"})
    assert L.check_result(tmp_path, 2, "pytest", "s", "a")[:3] == (1, [], [1])


@pytest.mark.parametrize("sm,junit,reason", [
    (summ(0), {}, "no_result"),                              # passed shard, JUnit missing
    (summ(0), {1: "<not xml"}, "no_result"),
    (summ(0, 0), {1: "<testsuite/>"}, "no_result"),          # shard count mismatch
    ({**summ(0), "sha": "other"}, {1: "<testsuite/>"}, "sha_mismatch"),
    ({**summ(0), "attempt": "other"}, {1: "<testsuite/>"}, "sha_mismatch"),
    ({**summ(0), "error": "bad_input"}, {}, "bad_input"),
    ({"shards": "x"}, {}, "sha_mismatch")])
def test_invalid_results(tmp_path, sm, junit, reason):
    write_result(tmp_path, sm, junit)
    with pytest.raises(L.Fail) as e:
        L.check_result(tmp_path, 1, "pytest", "s", "a")
    assert e.value.reason == reason
    with pytest.raises(L.Fail) as e:
        L.check_result(tmp_path / "missing", 1, "none", "s", "a")
    assert e.value.reason == "no_result"


def test_report_none_reads_no_junit(tmp_path):
    write_result(tmp_path, summ(0))
    assert L.check_result(tmp_path, 1, "none", "s", "a")[:3] == (0, [], [])


def test_clocks_are_per_job_so_queue_time_never_gives_124():
    now = L.parse_iso("2026-12-01T13:30:00Z")
    t = lambda s: L.iso(now - timedelta(seconds=s))  # noqa: E731
    queued = {"name": "test (2)", "status": "queued", "startedAt": "0001-01-01T00:00:00Z", "completedAt": None}
    running = {"name": "test (1)", "status": "in_progress", "startedAt": t(100), "completedAt": None}
    assert cirun.clock_verdict({"createdAt": t(2000), "jobs": [running, queued]}, 1800, now) == (75, "runner_unavailable")  # shard 2 never got a runner
    assert cirun.clock_verdict({"createdAt": t(2000), "jobs": [{**running, "startedAt": t(2000)}]}, 1800, now) is None      # 2000 s < 1800 + 300
    assert cirun.clock_verdict({"createdAt": t(3000), "jobs": [{**running, "startedAt": t(2200)}]}, 1800, now) == (124, "timeout")
    done = {**running, "status": "completed", "completedAt": t(700)}
    summ_q = {"name": "summarize", "status": "queued", "startedAt": "0001-01-01T00:00:00Z", "completedAt": None}
    assert cirun.clock_verdict({"createdAt": t(5000), "jobs": [done, summ_q]}, 1800, now) == (75, "runner_unavailable")
    assert cirun.clock_verdict({"createdAt": t(5000), "jobs": [done, {**summ_q, "status": "in_progress", "startedAt": t(700)}]}, 1800, now) == (75, "no_result")
    assert cirun.clock_verdict({"createdAt": t(30), "jobs": []}, 1800, now) is None
    assert cirun.clock_verdict({"createdAt": t(700), "jobs": []}, 1800, now) == (75, "runner_unavailable")


# ---- sweep ----
def stale(env, key, hours, push=True):
    attempt = (env.clock.now() - timedelta(hours=hours)).strftime("%Y%m%dT%H%M%SZ") + "-abcdef"
    if push:
        sh(env.top, "git", "push", "-q", "origin", f"HEAD:refs/heads/cirun/{key}/{attempt}")
    return attempt, sh(env.top, "git", "rev-parse", "HEAD")


def sweep(env, capsys):
    capsys.readouterr()
    assert cirun.main(["--repo", str(env.top), "--sweep"]) == 0
    return capsys.readouterr().out


def test_sweep_deletes_only_remote_refs_older_than_24h_with_no_active_run(env, capsys):
    old, _ = stale(env, "k1", 30)
    fresh, _ = stale(env, "k1", 2)
    busy, _ = stale(env, "k2", 40)
    env.gh_state({"runs": {"5": {"branch": f"cirun/k2/{busy}", "sha": "x", "status": "in_progress", "url": "u"}}})
    assert "refs_deleted=1" in sweep(env, capsys)
    left = env.origin_refs()
    assert len(left) == 2 and not any(old in r for r in left) and any(fresh in r for r in left) and any(busy in r for r in left)


def test_sweep_cleans_a_dead_attempt_and_marks_it_swept(env, capsys):
    attempt, sha = stale(env, "k3", 1)
    led = plant(env, "k3", attempt, sha=sha, status="pushed", deadline=L.iso(env.clock.now() - timedelta(minutes=5)))
    sweep(env, capsys)
    rec = led.read(attempt)
    assert (rec["status"], rec["reason"], rec["cleanup"], rec["exit"]) == ("swept", "swept:pushed", "done", None)
    assert env.origin_refs() == []


def test_sweep_never_touches_a_live_attempt_or_one_inside_its_deadline(env, capsys):
    attempt, sha = stale(env, "k4", 1)
    led = plant(env, "k4", attempt, sha=sha, status="running", pid=__import__("os").getpid(), deadline="2020-01-01T00:00:00Z")
    sweep(env, capsys)
    assert led.read(attempt)["status"] == "running" and len(env.origin_refs()) == 1
    led = plant(env, "k5", attempt, sha=sha, status="running", deadline=L.iso(env.clock.now() + timedelta(hours=1)))
    sweep(env, capsys)
    assert led.read(attempt)["status"] == "running"


def test_failed_lease_delete_ends_the_attempt_as_swept_with_cleanup_pending_then_retries(env, capsys):
    attempt, sha = stale(env, "k6", 1)
    led = plant(env, "k6", attempt, sha=sha, status="dispatched", deadline="2020-01-01T00:00:00Z")
    hook = env.top / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")          # a pre-push hook also runs on a delete push
    hook.chmod(0o755)
    sweep(env, capsys)
    rec = led.read(attempt)
    assert (rec["status"], rec["cleanup"]) == ("swept", "pending") and len(env.origin_refs()) == 1
    hook.unlink()
    sweep(env, capsys)
    assert led.read(attempt)["cleanup"] == "done" and env.origin_refs() == []


def test_cleanup_retry_renews_a_pending_cancel_and_keeps_the_ref_until_the_run_ends(env, capsys):
    attempt, sha = stale(env, "k7", 1)
    run = {"branch": f"cirun/k7/{attempt}", "sha": sha, "status": "in_progress", "own_status": True, "url": "u"}
    env.gh_state({"runs": {"9": run}})
    led = plant(env, "k7", attempt, sha=sha, run_id=9, status="timeout", exit=124, cleanup="pending", finished=L.iso(env.clock.now()))
    sweep(env, capsys)
    assert env.gh_state()["cancels"] == [9] and len(env.origin_refs()) == 1 and led.read(attempt)["cleanup"] == "pending"
    env.gh_state({"runs": {"9": {**run, "status": "completed"}}})
    sweep(env, capsys)
    assert led.read(attempt)["cleanup"] == "done" and env.origin_refs() == []


def test_old_finished_files_are_dropped_but_never_while_cleanup_is_pending(env, capsys):
    old = L.iso(env.clock.now() - timedelta(hours=30))
    a = plant(env, "k8", "20200101T000000Z-aaaaaa", status="passed", finished=old, cleanup="done")
    b = plant(env, "k8", "20200101T000001Z-bbbbbb", status="passed", finished=old, cleanup="pending", sha="a" * 40)
    sweep(env, capsys)
    assert a.read("20200101T000000Z-aaaaaa") is None and b.read("20200101T000001Z-bbbbbb")["cleanup"] in ("pending", "done")


def test_automatic_sweep_is_skipped_under_the_test_state_dir(env, capsys):
    stale(env, "k9", 50)
    env.pass_run()
    assert env.cirun(capsys)[0] == 0
    assert len(env.origin_refs()) == 1          # the 50 h old ref survived: only an explicit --sweep runs here


X = "a/test_x.py::test_y"
STOP = "FAILED a/test_x.py::test_y\n!!!! xdist.dsession.Interrupted: maximum crashed workers reached: 32 !!!!\n1 failed in 3 s"


@pytest.mark.parametrize("second,listed", [
    ({"exit": 137, "failed": []}, [2]),                                     # crashed, names no test
    (None, [2]),                                                            # lost: no result at all
    ({"exit": 1, "failed": [f"a/t.py::t{n}" for n in range(200)]}, [2]),    # a full list may be cut
    ({"exit": 1, "failed": [X], "excerpt": STOP}, [2]),                     # pytest stopped before the last test
    ({"exit": 1, "failed": [X], "excerpt": "FAILED a/test_x.py::test_y"}, []), ({"exit": 0}, [])])
def test_a_red_run_lists_each_shard_whose_failures_are_not_all_named(tmp_path, second, listed):
    """Land repeats only the failed tests when `no_report` is empty: anything beside a flaky test must not pass that way."""
    shards = [{"i": 1, "exit": 1, "failed": [X], "duration_s": 1.0}, *([{"i": 2, "duration_s": 1.0, **second}] if second else []), {"i": 3, "exit": 0, "duration_s": 1.0}]
    (tmp_path / "summary.json").write_text(json.dumps({"sha": "s", "attempt": "A", "run_attempt": 1, "shards": shards, "duration_s": 1.0, "error": None}))
    code, failed, no_report, _, _ = L.check_result(tmp_path, 3, "none", "s", "A", 1)
    assert (code, no_report) == (1, listed) and X in failed


@pytest.mark.parametrize("change,why", [({}, None), ({"I_SHARDS": "2"}, "bad input: args_json"), ({"I_KEY": "a b"}, "bad input: target or run_key"),
                                        ({"I_ATTEMPT": "x"}, "bad input: attempt"), ({"I_ARGS": "{}"}, "bad input: args_json")])
def test_the_workflow_checks_its_inputs(tmp_path, change, why):
    top = tmp_path
    (top / ".claude").mkdir()
    (top / L.TARGET_FILE).write_text(json.dumps({"targets": {"check": {"argv": ["true"], "shards": 4}}}))
    wf = L.load_yaml(Path(__file__).with_name("cirun_template.yml").read_text())
    env = {"I_TARGET": "check", "I_KEY": "k", "I_ATTEMPT": "20261225T120000Z-a1b2c3", "I_ARGS": "[]", "I_SHARDS": "4", "I_TIMEOUT": "1200", **change}
    cp = subprocess.run([sys.executable, "-c", wf["env"]["PY_CHECK"]], env=env, cwd=top, capture_output=True, text=True)
    assert (cp.returncode, cp.stderr[:len(why or "")]) == (1 if why else 0, why or "")
    assert set(wf["jobs"]) == {"shard", "summarize"}


def test_a_message_never_shows_the_password_of_a_remote(env, capsys):
    word = "made" + "up" + "word"
    sh(env.top, "git", "remote", "set-url", "origin", f"https://bot:{word}@git.example.com/acme/Widget.git")
    code, out, err = env.cirun(capsys)
    assert (code, out["reason"]) == (2, "ambiguous_remote") and "***@git.example.com" in err
    assert word not in err and word not in json.dumps(out)
    assert L.no_password("git@github.com:a/b https://x.org/a@b") == "git@github.com:a/b https://x.org/a@b"
