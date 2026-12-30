"""A passed AWS run counts once for the same code (cirun_reuse.py, contract section 6 step 5b)."""
import json
import os
import subprocess
from datetime import timedelta
from types import SimpleNamespace

import pytest

import cirun
import cirun_lib as L
import cirun_reuse
from cirun_testkit import TARGETS, Env, sh


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    passes(e)
    return e


def passes(env, exit_code=0, shards=1, **kw):
    env.pass_run(shards=shards, exit_codes=[exit_code] * shards, run_attempt=1, **kw)
    env.view({**env.done(), "attempt": 1})


def runs(env):
    return len(env.gh_state().get("dispatches", []))


def call(env, capsys, *args, new, code=0):
    """One cirun call; `new` says whether it must start a run on AWS."""
    before = runs(env)
    got, out, err = env.cirun(capsys, *args)
    assert got == code, (out, err)
    assert runs(env) - before == (1 if new else 0), (out, err)
    assert bool(out["reused_from"]) is (not new)
    return out, err


def source(env):
    """(path, record) of the only attempt so far."""
    (p,) = env.state.glob("cirun/*/*/*.json")
    return p, json.loads(p.read_text())


def sealed(parts):
    """The two fields as cirun writes them, for a record that is valid but about something else."""
    return {"parts": parts, "parts_sha256": cirun_reuse.seal(parts)}


def test_equal_code_from_another_run_key_is_a_hit(env, capsys):
    first, _ = call(env, capsys, "--key", "gate", new=True)
    refs = [c for c in env.log() if c[:2] == ["workflow", "run"]]
    second, _ = call(env, capsys, "--key", "hook", new=False)
    assert (second["reason"], second["url"], second["run_id"]) == ("passed", first["url"], first["run_id"])
    assert second["reused_from"]["attempt"] == first["attempt"] and second["reused_from"]["key"] == "gate"
    assert second["attempt"] != first["attempt"] and second["cleanup"] == "not_needed"
    rec = next(r for r in env.ledgers() if r["attempt"] == second["attempt"])
    assert (rec["status"], rec["exit"], rec["url"], rec["reused_from"]) == ("passed", 0, first["url"], second["reused_from"])
    assert [c for c in env.log() if c[:2] == ["workflow", "run"]] == refs and env.origin_refs() == []


def test_a_new_commit_with_the_same_files_is_a_hit_and_the_url_ends_the_last_line(env, capsys):
    first, _ = call(env, capsys, new=True)
    sh(env.top, "git", "commit", "-q", "--allow-empty", "-m", "same files")
    capsys.readouterr()
    assert cirun.main(["--repo", str(env.top)]) == 0
    last = capsys.readouterr().out.rstrip("\n").split("\n")[-1]
    assert last == f"cirun: exit 0, passed, reused {first['url']}" and runs(env) == 1


def test_a_file_that_aws_does_not_get_does_not_count(env, capsys):
    env.write(".claude/cirun-targets.json", json.dumps({**TARGETS, "only": ["a.txt"]}))
    sh(env.top, "git", "commit", "-q", "-am", "limit")
    sh(env.top, "git", "push", "-q", "origin", "main")
    call(env, capsys, new=True)
    env.write("gone.txt", "changed, but it stays here\n")
    call(env, capsys, new=False)
    env.write("a.txt", "changed, and it goes to AWS\n")
    call(env, capsys, new=True)


# ---- each part alone ----
def _file(env):
    env.write("a.txt", "two\n")


def _twin_target(env):
    doc = json.loads(json.dumps(TARGETS))
    doc["targets"]["twin"] = {"argv": ["make", "other"]}
    env.write(".claude/cirun-targets.json", json.dumps(doc))


@pytest.mark.parametrize("change,args", [
    pytest.param(_file, (), id="tree"),
    pytest.param(lambda env: None, ("--target", "twin"), id="target definition"),
    pytest.param(lambda env: None, ("--", "-x"), id="extra arguments"),
    pytest.param(lambda env: env.gh_state({"runson": "cpu=2"}), (), id="runner variable"),
])
def test_one_changed_part_starts_a_new_run(env, capsys, change, args):
    _twin_target(env)
    call(env, capsys, new=True)
    call(env, capsys, new=False)  # the base case is a hit, so the change below is what makes the difference
    change(env)
    call(env, capsys, *args, new=True)


@pytest.mark.parametrize("part,value", [("repo", "acme/other"), ("tree", "0" * 40), ("target", {"argv": ["true"]}), ("args", ["-x"]),
                                        ("shards", 2), ("runson", "cpu=2"), ("runson", None)])
def test_one_different_part_in_the_record_starts_a_new_run(env, capsys, part, value):
    call(env, capsys, new=True)
    p, rec = source(env)
    assert set(rec["parts"]) == {"repo", "tree", "target", "args", "shards", "runson"} and rec["parts"][part] != value
    p.write_text(json.dumps({**rec, **sealed({**rec["parts"], part: value})}))
    call(env, capsys, new=True)


def test_the_time_limit_is_not_a_part(env, capsys):
    call(env, capsys, new=True)
    call(env, capsys, "--timeout", "900", new=False)


def test_a_record_without_parts_is_never_used(env, capsys):
    call(env, capsys, new=True)
    p, rec = source(env)
    del rec["parts"]
    p.write_text(json.dumps(rec))
    call(env, capsys, new=True)


# ---- which record counts ----
def test_a_red_run_after_a_pass_starts_a_new_run(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    passes(env, exit_code=1)
    call(env, capsys, "--key", "hook", "--fresh", new=True, code=1)
    passes(env)
    call(env, capsys, "--key", "gate", new=True)
    call(env, capsys, "--key", "hook", new=False)  # the new pass is now the newest verdict


def test_a_timeout_after_a_pass_starts_a_new_run(env, capsys):
    call(env, capsys, new=True)
    p, rec = source(env)
    p.with_name("29990101T000000Z-abcdef.json").write_text(json.dumps({**rec, "exit": 124, "status": "timeout"}))
    env.clock.t += timedelta(seconds=1)
    call(env, capsys, "--key", "other", new=True)


def test_a_red_run_with_an_unknown_runner_variable_still_counts(env, capsys):
    call(env, capsys, new=True)
    env.gh_state({"runson_fail": True})
    passes(env, exit_code=1)
    call(env, capsys, "--fresh", new=True, code=1)
    env.gh_state({"runson_fail": False})
    passes(env)
    call(env, capsys, new=True)


def test_two_reuses_in_a_row_do_not_pass_24_hours(env, capsys):
    call(env, capsys, new=True)
    env.clock.t += timedelta(hours=23)
    second, _ = call(env, capsys, new=False)
    env.clock.t += timedelta(minutes=50)
    third, _ = call(env, capsys, new=False)
    assert third["reused_from"] == second["reused_from"]  # the source is the real run, never the reuse
    env.clock.t += timedelta(minutes=15)
    young = env.clock.t.timestamp()
    for p in env.state.glob("cirun/*/*/*.json"):  # keep the files "young": the age must come from the record
        os.utime(p, (young, young))
    call(env, capsys, new=True)


def test_a_pytest_pass_with_no_passed_test_starts_a_new_run(env, capsys):
    passes(env, shards=2, junit={"1": [], "2": []})
    out, _ = call(env, capsys, "--target", "unit", new=True)
    assert out["passed"] == 2
    call(env, capsys, "--target", "unit", new=False)
    p = env.state / "cirun" / "acme__widget" / out["key"] / f"{out['attempt']}.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "passed": 0}))
    call(env, capsys, "--target", "unit", new=True)


# ---- no clear answer: a new run ----
@pytest.mark.parametrize("text", ["{broken", "[]", ""])
def test_a_corrupt_ledger_file_starts_a_new_run(env, capsys, text):
    call(env, capsys, "--key", "gate", new=True)
    p, _ = source(env)
    bad = p.parent.parent / "other" / f"{(env.clock.now() - timedelta(days=2)).strftime('%Y%m%dT%H%M%SZ')}-abcdef.json"
    bad.parent.mkdir()
    bad.write_text(text)
    _, err = call(env, capsys, "--key", "hook", new=True)
    assert "no earlier pass used" in err
    assert str(bad) in err  # the message names the file, so someone can repair or remove it
    os.utime(bad, (0, 0))
    call(env, capsys, "--key", "hook", new=True)  # an old file date proves nothing: that run can be started again
    bad.rename(bad.with_name((env.clock.now() - timedelta(days=33)).strftime("%Y%m%dT%H%M%SZ") + "-abcdef.json"))
    call(env, capsys, "--key", "hook", new=False)  # GitHub starts no run again after 30 days


def test_github_gives_no_answer_about_the_run(env, capsys):
    call(env, capsys, new=True)
    env.gh_state({"fails": {"view": ["error connecting to api.github.com"]}})
    call(env, capsys, new=True)


def test_github_gives_no_answer_about_the_runner_variable(env, capsys):
    call(env, capsys, new=True)
    env.gh_state({"runson_fail": True})
    call(env, capsys, new=True)


@pytest.mark.parametrize("now", [{"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}, {"headSha": "0" * 40}, {"attempt": None}])
def test_a_run_that_github_no_longer_shows_as_this_pass(env, capsys, now):
    call(env, capsys, new=True)
    env.gh_state({"now": now})
    call(env, capsys, new=True)


def test_successful_workflow_with_newer_red_attempt(env, capsys):
    # a red test does not fail the job: attempt 2 has failed tests and GitHub still shows a success
    call(env, capsys, new=True)
    env.gh_state({"now": {"conclusion": "success", "attempt": 2}})
    call(env, capsys, new=True)


# ---- a record that is not clear counts against an older pass ----
def _newer(env, **changes):
    """A record of another key that ended one second after the only pass; a value of ... removes the field."""
    p, rec = source(env)
    env.clock.t += timedelta(seconds=5)
    new = {**rec, "key": "other", "attempt": "29990101T000000Z-abcdef", "finished": L.iso(L.parse_iso(rec["finished"]) + timedelta(seconds=1)), **changes}
    q = p.parent.parent / "other" / "29990101T000000Z-abcdef.json"
    q.parent.mkdir()
    q.write_text(json.dumps({k: v for k, v in new.items() if v is not ...}))
    return q


def answer(env, rec):
    """What the check says for this record's own code, without a whole cirun call: the earlier pass or None. A fault raises, as reuse() expects."""
    st = SimpleNamespace(workflow="cirun.yml", led=L.Ledger("acme/widget", "gate"), slug="acme/Widget", cfg=rec["parts"]["target"])
    return cirun_reuse._earlier_pass(st, rec["parts"])


def no_pass(env, rec):
    try:
        return answer(env, rec) is None
    except (KeyError, TypeError, ValueError):
        return True


RED = {"exit": 1, "status": "failed", "reason": "tests_failed"}


def test_a_newer_record_that_is_not_clear_stops_reuse(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    rec = source(env)[1]
    q = _newer(env, **RED)
    red = json.loads(q.read_text())
    timeout = {"status": "timeout", "exit": 124}
    for name, changes in {
        "red without parts": {"parts": ...}, "red with null parts": {"parts": None}, "red with some of the parts": {"parts": {"tree": "0" * 40}},
        "timeout without parts": {**timeout, "parts": ...}, "exit is text": {"exit": "1"}, "exit is true": {"exit": True}, "unknown exit": {"exit": 9},
        "red without an exit": {"exit": None}, "exit and status disagree": {"exit": 75}, "red without an end time": {"finished": None},
        "red that says it is a reuse": {"reused_from": {"key": "x"}},
    }.items():
        q.write_text(json.dumps({k: v for k, v in {**red, **changes}.items() if v is not ...}))
        assert no_pass(env, rec), name
    q.unlink()
    assert answer(env, rec) == rec  # without that record the pass is used


def _damaged(v):
    """Every copy of v with one value, at any depth, changed or removed."""
    for k in list(v) if isinstance(v, dict) else range(len(v)) if isinstance(v, list) else ():
        without = {x: y for x, y in v.items() if x != k} if isinstance(v, dict) else v[:k] + v[k + 1:]
        yield without
        for new in ("damaged", None, *_damaged(v[k])):
            if new != v[k]:
                copy = v.copy()
                copy[k] = new
                yield copy


def test_a_newer_red_run_with_parts_damaged_at_any_depth_stops_reuse(env, capsys):
    call(env, capsys, "--key", "gate", "--", "-x", new=True)
    rec = source(env)[1]
    q = _newer(env, **RED)
    red, seen = json.loads(q.read_text()), 0
    for parts in _damaged(rec["parts"]):
        q.write_text(json.dumps({**red, "parts": parts}))
        assert no_pass(env, rec), parts
        seen += 1
    assert seen > 30
    q.write_text(json.dumps({**red, **sealed({**rec["parts"], "target": {**rec["parts"]["target"], "argv": ["true"]}})}))
    assert answer(env, rec) == rec  # undamaged parts about another target do not count


@pytest.mark.parametrize("changes", [
    pytest.param({"exit": 75, "status": "unavailable", "reason": "push_refused", "parts": ..., "run_id": None, "dispatch_tried": ...}, id="never started"),
    pytest.param({"exit": None, "status": "swept", "finished": None, "parts": ..., "run_id": None, "dispatch_tried": ...}, id="swept"),
])
def test_a_newer_record_without_a_verdict_does_not_hide_the_pass(env, capsys, changes):
    call(env, capsys, "--key", "gate", new=True)
    _newer(env, **changes)
    call(env, capsys, "--key", "gate", new=False)


def test_a_dispatched_run_without_a_saved_id_stops_reuse(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    _newer(env, exit=None, status="swept", finished=None, parts=..., run_id=None, dispatch_tried=True)
    call(env, capsys, "--key", "gate", new=True)


def test_a_newer_red_run_on_other_code_does_not_hide_the_pass(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    _newer(env, **RED, **sealed({**source(env)[1]["parts"], "tree": "0" * 40}))
    call(env, capsys, "--key", "gate", new=False)


def test_a_new_pass_ends_the_effect_of_an_unclear_record(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    _newer(env, **RED, parts=...)
    call(env, capsys, "--key", "gate", new=True)
    call(env, capsys, "--key", "hook", new=False)


def test_a_pass_with_one_damaged_field_is_not_used(env, capsys):
    passes(env, shards=2, junit={"1": [], "2": []})
    call(env, capsys, "--target", "unit", new=True)
    p, rec = source(env)
    assert answer(env, rec) == rec
    for field, value in [("passed", -1), ("passed", 0), ("passed", "2"), ("passed", True), ("passed", None), ("status", "failed"),
                         ("reason", "tests_failed"), ("failed", ["t.A::test_x"]), ("failed", None), ("no_report", [1]), ("exit", False),
                         ("run_attempt", "1"), ("run_attempt", None), ("run_id", "1001"), ("sha", None), ("finished", "yesterday")]:
        p.write_text(json.dumps({**rec, field: value}))
        assert no_pass(env, rec), (field, value)


def test_a_red_run_that_ends_during_the_check_starts_a_new_run(env, capsys, monkeypatch):
    call(env, capsys, "--key", "gate", new=True)
    q = _newer(env, **RED)
    red, real, late = q.read_text(), cirun_reuse._gh, []
    q.unlink()

    def gh(*a):
        if a[:2] == ("run", "view"):
            late.append(q.write_text(red))
        return real(*a)
    monkeypatch.setattr(cirun_reuse, "_gh", gh)
    _, err = call(env, capsys, "--key", "gate", new=True)
    assert len(late) == 1 and "no earlier pass used" not in err  # the second look found it, not a fault


# ---- an older run that someone started again on GitHub ----
@pytest.mark.parametrize("exit_code", [0, 1])
def test_an_older_equal_run_with_a_newer_attempt_starts_a_new_run(env, capsys, exit_code):
    passes(env, exit_code=exit_code)
    old, _ = call(env, capsys, "--key", "gate", new=True, code=exit_code)
    env.clock.t += timedelta(seconds=5)
    passes(env)
    call(env, capsys, "--key", "hook", "--fresh", new=True)
    call(env, capsys, "--key", "gate", new=False)  # the older run was not started again
    env.gh_state({"now_of": {str(old["run_id"]): {"attempt": 2}}})
    call(env, capsys, "--key", "gate", new=False)  # attempt 2 ended before the pass started: the pass is newer
    env.gh_state({"now_of": {str(old["run_id"]): {"attempt": 2, "updatedAt": L.iso(env.clock.now())}}})
    call(env, capsys, "--key", "gate", new=True)


def test_an_older_timeout_counts_only_when_it_was_started_again(env, capsys):
    old, _ = call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    p.write_text(json.dumps({**rec, "exit": 124, "status": "timeout", "reason": "timeout", "run_attempt": None}))
    env.clock.t += timedelta(seconds=5)
    call(env, capsys, "--key", "hook", new=True)
    call(env, capsys, "--key", "gate", new=False)
    env.gh_state({"now_of": {str(old["run_id"]): {"attempt": 2, "startedAt": L.iso(env.clock.now()), "updatedAt": L.iso(env.clock.now())}}})
    call(env, capsys, "--key", "gate", new=True)


@pytest.mark.parametrize("with_parts", [True, False])
def test_a_run_older_than_24_hours_that_is_started_again_starts_a_new_run(env, capsys, with_parts):
    old, _ = call(env, capsys, "--key", "gate", new=True)
    if not with_parts:  # a record from before this feature
        p, rec = source(env)
        p.write_text(json.dumps({k: v for k, v in rec.items() if k not in ("parts", "parts_sha256")}))
    env.clock.t += timedelta(hours=30)
    call(env, capsys, "--key", "hook", new=True)
    assert cirun.main(["--repo", str(env.top), "--sweep"]) == 0
    kept = env.state / "cirun" / "acme__widget" / "gate" / "old" / f"{old['attempt']}.json"
    assert kept.exists() and len(env.ledgers()) == 1  # out of sight for all other readers of the ledger
    call(env, capsys, "--key", "gate", new=False)
    env.gh_state({"now_of": {str(old["run_id"]): {"attempt": 2, "updatedAt": L.iso(env.clock.now())}}})
    call(env, capsys, "--key", "gate", new=True)


def test_many_older_runs_need_no_call_of_their_own(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    run = {"status": "completed", "conclusion": "success", "headSha": "x", "attempt": 1, "startedAt": rec["finished"], "updatedAt": "2026-01-01T00:00:00Z"}
    env.gh_state({"listed": [{**run, "databaseId": i} for i in range(5000, 5112)]})  # the last 12 are not among the newest 100
    old = p.parent / "old"
    old.mkdir()
    for i in range(5000, 5112):
        q = old / f"{(env.clock.now() - timedelta(days=3)).strftime('%Y%m%dT%H%M%SZ')}-{i:06x}.json"
        q.write_text(json.dumps({**rec, "run_id": i, "finished": "2026-12-01T00:00:00Z"}))
    before = len(env.log())
    assert answer(env, rec) == rec
    assert [c[:2] + c[-3:-2] for c in env.log()[before:]] == [["run", "view", "acme/Widget"], ["run", "list", "100"], ["run", "list", "1000"]]


def test_runs_in_the_list_of_newest_runs_need_no_call_of_their_own(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    rec = source(env)[1]
    _newer(env, run_id=77, finished=L.iso(L.parse_iso(rec["finished"]) - timedelta(seconds=60)), parts=...)  # from before this feature
    run = {"databaseId": 77, "status": "completed", "conclusion": "success", "headSha": "x", "startedAt": L.iso(env.clock.now()), "updatedAt": L.iso(env.clock.now())}
    for attempt, used in ((1, rec), (2, None)):
        env.gh_state({"listed": [{**run, "attempt": attempt}]})
        assert answer(env, rec) == used
    assert not [c for c in env.log() if c[:3] == ["run", "view", "77"]]


def test_the_sweep_keeps_only_records_of_runs_that_github_can_start_again(env, capsys):
    first, _ = call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    call(env, capsys, "--key", "hook", new=False)
    repo = env.state / "cirun" / "acme__widget"
    p.with_name("20260101T000000Z-abcdef.json").write_text(json.dumps({**rec, "exit": 75, "status": "unavailable", "reason": "push_refused", "run_id": None}))
    env.clock.t += timedelta(hours=30)
    assert cirun.main(["--repo", str(env.top), "--sweep"]) == 0
    assert [p.stem for p in repo.glob("*/old/*.json")] == [first["attempt"]] and env.ledgers() == []  # the reuse has no run of its own
    env.clock.t += timedelta(days=32)
    second, _ = call(env, capsys, "--key", "hook", new=True)
    env.clock.t += timedelta(hours=30)
    assert cirun.main(["--repo", str(env.top), "--sweep"]) == 0
    assert [p.stem for p in repo.glob("*/old/*.json")] == [second["attempt"]]


# ---- a run whose verdict cirun did not read ----
@pytest.mark.parametrize("changes", [
    pytest.param({"exit": 75, "status": "unavailable", "reason": "network"}, id="network stop"),
    pytest.param({"exit": 75, "status": "unavailable", "reason": "no_result"}, id="no result"),
    pytest.param({"exit": 3, "status": "superseded", "reason": "superseded"}, id="superseded"),
    pytest.param({"exit": 130, "status": "interrupted", "reason": "interrupted"}, id="interrupted"),
    pytest.param({"exit": None, "status": "swept", "reason": "swept:running"}, id="swept"),
    pytest.param({"exit": None, "status": "running", "finished": None}, id="cirun died"),
])
def test_a_run_whose_verdict_nobody_read_counts_when_it_ended_on_github(env, capsys, changes):
    call(env, capsys, "--key", "gate", new=True)
    rec = source(env)[1]
    _newer(env, **changes, run_id=77, run_attempt=None)
    end = {"startedAt": L.iso(env.clock.now()), "updatedAt": L.iso(env.clock.now())}
    env.gh_state({"now_of": {"77": {**end, "conclusion": "cancelled"}}})
    assert answer(env, rec) == rec
    env.gh_state({"now_of": {"77": end}})  # red tests also end as a success
    assert answer(env, rec) is None
    env.gh_state({"now_of": {"77": {**end, "updatedAt": "2026-01-01T00:00:00Z"}}})  # it ended before the pass started
    assert answer(env, rec) == rec


# ---- attempts: GitHub shows the latest one only ----
READ, TIMEOUT = {"exit": 0, "status": "passed", "run_attempt": 1}, {"exit": 124, "status": "timeout", "run_attempt": None}
LOST, DIED = {"exit": 75, "status": "unavailable", "reason": "network"}, {"exit": None, "status": "running", "finished": None}
CANCELLED, WORKS = {"conclusion": "cancelled"}, {"status": "in_progress", "conclusion": None}


def test_an_attempt_that_cirun_did_not_read_is_never_hidden_by_a_later_one(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    rec = source(env)[1]
    q = _newer(env)
    now = {"startedAt": L.iso(env.clock.now()), "updatedAt": L.iso(env.clock.now())}
    older = L.iso(L.parse_iso(rec["finished"]) - timedelta(seconds=1))
    for record, attempt, shown, used in [
        (READ, 1, {}, True), (READ, 2, CANCELLED, True), (READ, 2, {}, False), (READ, 2, WORKS, False),
        (READ, 3, CANCELLED, False),  # attempt 2 can be red
        ({**RED, "run_attempt": 1}, 1, {}, False), ({**RED, "run_attempt": 1}, 2, CANCELLED, False),  # red, and it ended after the pass started
        ({**READ, "run_attempt": 2}, 1, {}, False),  # GitHub shows less than cirun saw
        (TIMEOUT, 1, CANCELLED, False), (TIMEOUT, 1, {}, False), (TIMEOUT, 2, CANCELLED, False),
        ({**LOST, "run_attempt": None}, 1, CANCELLED, True), ({**LOST, "run_attempt": None}, 2, CANCELLED, False),
        ({**LOST, "run_attempt": 1}, 1, {}, False), ({**LOST, "run_attempt": 1}, 2, CANCELLED, False),  # it saw attempt 1 end and lost its result
        ({**DIED, "run_attempt": None}, 1, WORKS, True), ({**DIED, "run_attempt": None}, 2, WORKS, False), ({**DIED, "run_attempt": 1}, 2, CANCELLED, False),
        ({**READ, "status": "failed"}, 1, {}, False),  # the record is damaged
    ]:
        q.write_text(json.dumps({**rec, "run_id": 77, "finished": older, **record}))
        env.gh_state({"now_of": {"77": {**now, "attempt": attempt, **shown}}})
        assert answer(env, rec) == (rec if used else None), (record, attempt, shown)
        if shown is not WORKS:
            env.gh_state({"now_of": {"77": {"attempt": attempt, **shown, "updatedAt": "2026-01-01T00:00:00Z"}}})
            assert answer(env, rec) == rec, ("ended before the pass started", record, attempt, shown)


# ---- the order of two runs comes from GitHub, never from the time at which cirun read the result ----
def test_a_pass_whose_result_came_late_does_not_hide_a_newer_red_run(env, capsys):
    def red_run(_poll):  # it starts and ends while the first call waits, and that call reads its own result 10 minutes later
        env.clock.on_poll = None
        passes(env, exit_code=1)
        call(env, capsys, "--key", "hook", "--fresh", new=True, code=1)
        passes(env)
        env.clock.t += timedelta(minutes=10)
    env.view({"status": "in_progress", "conclusion": None, "jobs": [], "createdAt": L.iso(env.clock.now())})
    env.clock.on_poll = red_run
    code, first, _ = env.cirun(capsys, "--key", "gate")
    ended = {r["key"]: (r["exit"], r["finished"]) for r in env.ledgers()}
    assert code == 0 and runs(env) == 2 and ended["gate"][1] > ended["hook"][1] and ended["hook"][0] == 1  # the pass looks newer
    env.clock.t += timedelta(seconds=1)  # else both passes can end in the same second, and the file order picks one
    second, _ = call(env, capsys, "--key", "gate", new=True)
    third, _ = call(env, capsys, "--key", "hook", new=False)  # this pass started after the red run ended
    assert third["url"] == second["url"] != first["url"]


# ---- the ledger changes while GitHub answers ----
def _during(env, monkeypatch, *writes):
    """Each write happens at one check of the pass on GitHub, in this order; returns the list of the checks."""
    real, todo, checks = cirun_reuse._gh, list(writes), []

    def gh(*a):
        if a[:2] == ("run", "view") and a[2] != "77":
            checks.append(a[2])
            if todo:
                todo.pop(0)()
        return real(*a)
    monkeypatch.setattr(cirun_reuse, "_gh", gh)
    return checks


@pytest.mark.parametrize("before,after,shown,used", [
    pytest.param(None, LOST, {}, False, id="a lost run appears"),
    pytest.param(DIED, LOST, {}, False, id="a working run is lost"),
    pytest.param(None, LOST, CANCELLED, True, id="a cancelled run appears"),
    pytest.param(None, DIED, WORKS, True, id="a run starts"),
])
def test_a_record_that_changes_during_the_check_gets_the_same_check(env, capsys, monkeypatch, before, after, shown, used):
    call(env, capsys, "--key", "gate", new=True)
    rec = source(env)[1]
    q = _newer(env, run_id=77, run_attempt=None, **(before or after))
    new = {**json.loads(q.read_text()), **after}
    if not before:
        q.unlink()
    end = {"startedAt": L.iso(env.clock.now()), "updatedAt": L.iso(env.clock.now())}
    env.gh_state({"now_of": {"77": {**end, **WORKS}}})

    def write():
        q.write_text(json.dumps(new))
    checks = _during(env, monkeypatch, write, lambda: env.gh_state({"now_of": {"77": {**end, **shown}}}))
    assert answer(env, rec) == (rec if used else None)
    assert len(checks) == 2  # the changed record caused a second round


def test_a_new_pass_during_the_check_is_compared_with_every_run_again(env, capsys, monkeypatch):
    call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    early, late = (L.iso(L.parse_iso(rec["finished"]) + timedelta(seconds=s)) for s in (-60, -30))
    p.with_name("20261201T000000Z-abcdef.json").write_text(json.dumps({**rec, "run_id": 77, **LOST}))
    env.gh_state({"now_of": {"77": {"updatedAt": late}, "78": {"headSha": rec["sha"], "startedAt": early}}})
    assert answer(env, rec) == rec  # the lost run ended before this pass started
    newer = {**rec, "run_id": 78, "finished": L.iso(env.clock.now() + timedelta(seconds=5))}
    env.clock.t += timedelta(seconds=9)
    checks = _during(env, monkeypatch, lambda: p.with_name("29990101T000000Z-abcdef.json").write_text(json.dumps(newer)))
    assert answer(env, rec) is None  # the lost run ended after the start of the newer pass
    assert checks == [str(rec["run_id"]), "78", str(rec["run_id"])]  # the first pass is now one of the other runs


@pytest.mark.parametrize("gone", [
    pytest.param(lambda q, rec: q.unlink(), id="removed"),
    pytest.param(lambda q, rec: q.rename(q.with_name("20261202T000000Z-abcdef.json")).write_text(json.dumps({**rec, "run_id": 78})), id="removed and a newer pass appears"),
    pytest.param(lambda q, rec: q.write_text(json.dumps({**rec, **RED, **sealed({**rec["parts"], "tree": "0" * 40})})), id="now about other code"),
])
def test_a_record_that_goes_away_during_the_check_starts_a_new_run(env, capsys, monkeypatch, gone):
    call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    q = p.with_name("20261201T000000Z-abcdef.json")
    q.write_text(json.dumps({**rec, **DIED, "run_id": 77, "run_attempt": None}))
    newer = {**rec, "finished": L.iso(env.clock.now() + timedelta(seconds=5))}
    env.clock.t += timedelta(seconds=9)
    env.gh_state({"now_of": {"77": WORKS, "78": {"headSha": rec["sha"], "startedAt": L.iso(env.clock.now())}}})
    assert answer(env, rec) == rec  # that run still works: no doubt
    checks = _during(env, monkeypatch, lambda: gone(q, newer))
    assert answer(env, rec) is None and len(checks) == 1  # its end can be red, and no record says so any more


def test_a_ledger_that_never_comes_to_rest_starts_a_new_run(env, capsys, monkeypatch):
    call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    env.gh_state({"now_of": {"77": {**WORKS}}})
    q = p.with_name("20261201T000000Z-abcdef.json")
    writes = [lambda i=i: q.write_text(json.dumps({**rec, **DIED, "run_id": 77, "deadline": i})) for i in range(9)]
    checks = _during(env, monkeypatch, *writes)
    assert answer(env, rec) is None and len(checks) == 5


# ---- a run that still works ----
def test_cache_hit_preserves_running_fresh_attempt(env, capsys):
    call(env, capsys, "--key", "gate", new=True)
    p, rec = source(env)
    child = subprocess.Popen(["/bin/sleep", "60"])
    try:
        running = {**rec, "attempt": "20261201T000000Z-abcdef", "status": "running", "exit": None, "finished": None, "run_id": 77,
                   "pid": child.pid, "pid_start": L.proc_start(child.pid)}
        q = p.with_name("20261201T000000Z-abcdef.json")
        q.write_text(json.dumps(running))
        env.gh_state({"now_of": {"77": {"status": "in_progress", "conclusion": None}}})
        call(env, capsys, "--key", "gate", new=False)
        assert json.loads(q.read_text()) == running and child.poll() is None and not env.gh_state().get("cancels")
        call(env, capsys, "--key", "gate", "--fresh", new=True)  # a real start still supersedes it
        assert json.loads(q.read_text())["superseded_by"] and env.gh_state()["cancels"] == [77]
    finally:
        child.kill()
        child.wait()


def test_fresh_starts_a_new_run_and_its_pass_can_be_used(env, capsys):
    call(env, capsys, new=True)
    second, _ = call(env, capsys, "--fresh", new=True)
    third, _ = call(env, capsys, new=False)
    assert third["url"] == second["url"]
