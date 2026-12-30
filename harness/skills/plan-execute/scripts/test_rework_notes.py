"""Notes on failing tests outside the change, through the real verify path."""
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import egress
import manifest_io as mio
import review_context as rc
import rework
import rework_notes as rn
from test_verify import _begin_doing, _verify_sess, make_plan, vfy, write_closeout

ID = "tests/test_a.py::test_x"
LOCAL = f"FAILED {ID} - AssertionError: boom"
JUNIT = "tests.test_a.TestC::t"
HEAD = "## Failing tests this plan did not change"
RUN_GIT = rn.mt.run_git


@pytest.fixture(autouse=True)
def no_machine_speed(monkeypatch):
    """Most tests check what a note says, so a busy machine must not cut its git calls short."""
    monkeypatch.setattr(rn, "TOTAL_SECONDS", 600)
    monkeypatch.setattr(rn, "CHECK_SECONDS", 600)
    monkeypatch.setattr(rn.mt, "run_git",
                        lambda tree, args, timeout: RUN_GIT(tree, args, max(timeout, 600) if timeout > 0 else timeout))


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(cwd, path, body):
    (cwd / path).parent.mkdir(exist_ok=True)
    (cwd / path).write_text(body)
    git(cwd, "add", path)
    git(cwd, "commit", "-qm", "change")
    return git(cwd, "rev-parse", "HEAD")


class World:
    """A plan in a real clone of a real origin, with a gate that prints ``output`` and fails."""

    def __init__(self, tmp_path, output=None, base=True, cwd=None):
        output = LOCAL if output is None else output
        gates = {"redx": {"kind": "argv", "argv": ["sh", "-c", 'cat "$0"; exit 1', str(tmp_path / "out")]}}
        if cwd:
            gates["redx"]["cwd"] = cwd
        (tmp_path / "out").write_text(output + "\n")
        self.plan = make_plan(tmp_path, [_verify_sess(["redx"], max_rework=2)], gates=gates)
        self.root = tmp_path / "proj"
        git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.root, "init", "-q", "-b", "main")
        (self.root / ".gitignore").write_text("_plans/\n.claude/\n")
        git(self.root, "add", ".gitignore")
        commit(self.root, "tests/test_a.py", "a\n")
        self.base = commit(self.root, "src/mod.py", "m\n")
        git(self.root, "remote", "add", "origin", str(tmp_path / "origin.git"))
        git(self.root, "push", "-q", "origin", "main")
        git(tmp_path, "clone", "-q", "origin.git", "other")
        self.other = tmp_path / "other"
        git(self.root, "checkout", "-q", "-b", "plan/x")
        if base:
            rc.record_base(self.plan, "s01", self.base)

    def main_moves(self, path="tests/test_a.py"):
        sha = commit(self.other, path, "newer\n")
        git(self.other, "push", "-q", "origin", "main")
        return sha

    def fail(self):
        _begin_doing(self.plan, "s01")
        write_closeout(self.plan, "s01")
        vfy.verify_begin(self.plan, "s01")
        out = vfy.verify_run_argv(self.plan, "s01", "redx")
        assert out["action"] == "rework", out
        return out, Path(out["feedback_file"]).read_text()

    def events(self, name):
        lines = (self.plan / "run.ndjson").read_text().split("\n")
        return [r for r in (json.loads(x) for x in lines if x) if r["event"] == name]


def sibling(plans, name, extra=b"", file="tests/test_a.py", event="rework_note"):
    d = plans / name
    d.mkdir(parents=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    tests = [{"id": ID, "repo_file": file}] if event == "rework_note" else [[ID, file]]
    rec = {"ts": now, "event": event, "failed_tests" if event == "gate_remote" else "tests": tests}
    (d / "run.ndjson").write_bytes(extra + json.dumps(rec).encode() + b"\n")


def test_local_result_gets_main_commit_and_other_plan(tmp_path):
    w = World(tmp_path)
    sha = w.main_moves()
    sibling(w.plan.parent, "other-plan")
    out, brief = w.fail()
    assert HEAD in brief and sha[:12] in brief and "other-plan" in brief and "does not have it" in brief
    assert out["outside_test"] == [{"test": ID, "commit": sha, "in_tree": False}]
    assert w.events("test_failures")[0]["source"] == "local"
    assert w.events("rework_note")[0]["tests"][0]["noted"] is True
    # what this plan logs is what another plan's note reads
    line = [x for x in (w.plan / "run.ndjson").read_text().split("\n") if '"rework_note"' in x][0]
    assert rn._failed_ids(line, "") == {(ID, "tests/test_a.py")}


def test_remote_result_with_junit_id(tmp_path, monkeypatch):
    w = World(tmp_path)
    sha = w.main_moves()
    monkeypatch.setattr(vfy, "run_argv", lambda *a: {
        "returncode": 1, "stdout": f"cirun exit 1\nfailed:\n  {JUNIT}", "stderr": "",
        "failed_tests": [[JUNIT, "tests/test_a.py"]]})
    out, brief = w.fail()
    assert JUNIT in brief and sha[:12] in brief
    assert w.events("test_failures")[0]["source"] == "remote"


def test_main_merged_in_the_middle_of_the_session(tmp_path):
    w = World(tmp_path)
    w.main_moves()
    git(w.root, "fetch", "-q", "origin")
    git(w.root, "merge", "-q", "--no-ff", "-m", "merge", "origin/main")
    out, brief = w.fail()
    assert "this tree has it" in brief and out["outside_test"][0]["in_tree"] is True


def test_earlier_edit_taken_back_counts_as_changed(tmp_path):
    w = World(tmp_path)
    w.main_moves()
    commit(w.root, "tests/test_a.py", "edit\n")
    commit(w.root, "tests/test_a.py", "a\n")
    out, brief = w.fail()
    assert HEAD not in brief and "outside_test" not in out
    assert w.events("rework_note")[0]["tests"][0]["by_plan"] is True


def test_scan_failure_naming_a_plan_file_gets_no_outside_note(tmp_path):
    w = World(tmp_path, output=f"E  offender: src/mod.py:3\n{LOCAL}")
    w.main_moves()
    commit(w.root, "src/mod.py", "bad\n")
    assert HEAD not in w.fail()[1]


def test_touches_of_an_item_counts_as_changed(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.main_moves()
    manifest = mio.load_manifest(w.plan)
    manifest["items"][0]["touches"] = "tests/test_a.py, x.py"
    monkeypatch.setattr(rn.mio, "load_manifest", lambda plan_dir: manifest)
    assert HEAD not in w.fail()[1]


def test_secret_like_plan_name_leaves_the_brief_unchanged(tmp_path, monkeypatch):
    w = World(tmp_path)
    sibling(w.plan.parent, "other-plan")
    monkeypatch.setattr(egress, "_text_hit", lambda text, name: "hit")
    out, brief = w.fail()
    assert HEAD not in brief and "outside_test" not in out
    assert w.events("rework_note")[0]["tests"][0]["noted"] is False


def test_sibling_log_in_primary_checkout_and_broken_log(tmp_path):
    w = World(tmp_path)
    linked = tmp_path / "linked"
    git(w.root, "worktree", "add", "-q", str(linked))
    sibling(w.root / "_plans", "primary-plan", extra=b'\xff bad "failed_tests"\n[1]\n')
    outer = tmp_path / "elsewhere" / "me"
    outer.mkdir(parents=True)
    pair = (ID, "tests/test_a.py")
    found = rn._other_plans(outer, str(linked), {pair}, time.monotonic() + 20)
    assert found == {pair: ["primary-plan"]}


def test_failure_of_an_earlier_attempt_is_not_used(tmp_path):
    w = World(tmp_path)
    w.main_moves()
    w.fail()
    (tmp_path / "out").write_text("lint failed, no test id\n")
    out, brief = w.fail()
    assert HEAD not in brief and "outside_test" not in out
    assert len(w.events("rework_note")) == 1


def test_held_review_that_quotes_a_failure_gives_no_note(tmp_path):
    state = {"rework_count": 0}
    rn.record(tmp_path, "s01", state, "rev", LOCAL, [{"name": "rev", "kind": "skill"}])
    rn.record(tmp_path, "s01", state, None, LOCAL, [])
    assert "test_failures" not in state


def test_no_base_still_notes_the_other_plan(tmp_path):
    w = World(tmp_path, base=False)
    w.main_moves()
    sibling(w.plan.parent, "other-plan")
    brief = w.fail()[1]
    assert "other-plan" in brief and "Newer commit" not in brief


def test_failed_fetch_uses_the_known_ref_and_says_how_old(tmp_path):
    w = World(tmp_path)
    w.main_moves()
    git(w.root, "fetch", "-q", "origin")
    git(w.root, "remote", "set-url", "origin", str(tmp_path / "gone"))
    assert "The fetch of main failed" in w.fail()[1]


@pytest.mark.parametrize("script", ["exit 128", "sleep 30"])
def test_git_that_fails_or_hangs_keeps_the_rework(tmp_path, monkeypatch, script):
    w = World(tmp_path)
    w.main_moves()
    shim = tmp_path / "bin"
    shim.mkdir()
    # rev-parse passes: the plan's own tree lookups keep their own time limits, outside the note's.
    real = shutil.which("git")
    (shim / "git").write_text(f'#!/bin/sh\ncase "$*" in *rev-parse*) exec {real} "$@";; esac\n{script}\n')
    (shim / "git").chmod(0o755)
    monkeypatch.setattr(rn, "TOTAL_SECONDS", 1)
    monkeypatch.setattr(rn.mt, "run_git", RUN_GIT)    # this test is about the real time limits
    facts, spent = rn._facts, []

    def with_bad_git(*args):   # only the note's own git is broken, not the rest of verify
        with monkeypatch.context() as m:
            m.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
            started = time.monotonic()
            try:
                return facts(*args)
            finally:
                spent.append(time.monotonic() - started)   # the note alone: a busy machine slows verify

    monkeypatch.setattr(rn, "_facts", with_bad_git)
    out, brief = w.fail()
    assert HEAD not in brief and out["attempt"] == 1 and spent[0] < 15
    assert w.events("rework_note")[0]["tests"][0]["by_plan"] is None


def test_slow_git_does_not_change_the_decision_just_below_the_time_limit(tmp_path, monkeypatch):
    """The note's git runs only after the rework decision, which reads the plan's clock."""
    w = World(tmp_path)
    order = []
    monkeypatch.setattr(rn.mt, "run_git", lambda *a, **k: order.append("git") or (None, ""))
    evaluate = rework.arw.evaluate_auto_failure
    monkeypatch.setattr(rework.arw, "evaluate_auto_failure",
                        lambda *a, **k: order.append("decide") or evaluate(*a, **k))
    w.fail()
    assert order[0] == "decide" and "git" in order[1:]


@pytest.mark.parametrize("line,found", [
    ("FAILED t/a.py::t - boom\n", "t/a.py::t"),
    ("ERROR t/a.py::C::t\n", "t/a.py::C::t"),
    ("FAILEDID s t/a.py\n", "t/a.py"),                 # a collection error: the file is the test
    # a parameter: a cut-off id looks whole, so none counts
    ("FAILED t/a.py::t[a) - x] - AssertionError: (1\n", None),
    ("FAILEDID s t/a.py::t[arr(0)] - boom\n", None),
    ("FAILED t/a.py::t[a] - b] - boom\n", None),
    # the end of the text can be a cut
    ("FAILED t/a.py::test_fo", None),
    # no marker at the line start: the start can be a cut
    ("sts/a.py::t FAILED\n", None),
    ("E   FAILED t/a.py::t - quoted\n", None),
    ("FAILEDID s t/a.pyc\n", None),
])
def test_only_a_certain_test_id_is_taken_from_text(line, found):
    assert [i for i, _ in rn._local_tests(line)] == ([found] if found else [])


@pytest.mark.parametrize("test_id", ["a.b::t[x] y]", "a/b.py::t[a]", "too long"])
def test_a_remote_id_that_can_be_cut_off_is_not_recorded(tmp_path, test_id):
    state = {}
    test_id = "a.b::" + "t" * 300 if test_id == "too long" else test_id
    rn.record(tmp_path, "s01", state, "redx", "", [{"name": "redx", "kind": "argv"}], [[test_id, "a/b.py"]])
    assert not state


@pytest.mark.parametrize("file,event", [
    ("pkg2/tests/test_a.py", "gate_remote"),    # same id, another file
    ("pkg2/tests/test_a.py", "rework_note"),
])
def test_same_id_in_another_file_is_not_the_same_test(tmp_path, file, event):
    w = World(tmp_path)
    commit(w.root, "pkg2/other.py", "x\n")
    sibling(w.plan.parent, "other-plan", file=file, event=event)
    assert HEAD not in w.fail()[1]
    assert w.events("rework_note")[0]["tests"][0]["other_plans"] == []


def test_another_plans_unresolved_local_file_is_not_matched(tmp_path):
    """Its file is relative to a gate folder this plan cannot know."""
    pair = (ID, "tests/test_a.py")
    sibling(tmp_path, "local-plan", event="test_failures")
    sibling(tmp_path, "unknown-path-plan", file=None)
    sibling(tmp_path, "remote-plan", event="gate_remote")
    found = rn._other_plans(tmp_path / "me", None, {pair}, time.monotonic() + 20)
    assert found == {pair: ["remote-plan"]}


def test_two_gates_with_one_id_in_two_files_stay_two_tests(tmp_path):
    groups = {g: {"tests": [[ID, f]], "named": [], "rooted": True}
              for g, f in (("one", "pkg1/tests/test_a.py"), ("two", "pkg2/tests/test_a.py"))}
    entries, _ = rn._facts(tmp_path, "s01", groups)
    assert [e["file"] for e in entries] == ["pkg1/tests/test_a.py", "pkg2/tests/test_a.py"]


def test_main_commit_to_a_file_that_only_ends_alike_is_not_attributed(tmp_path):
    w = World(tmp_path)
    (w.other / "other").mkdir()
    w.main_moves("other/tests/test_a.py")
    brief = w.fail()[1]
    assert HEAD not in brief and w.events("rework_note")[0]["tests"][0]["main_commit"] is None


def test_local_file_with_two_candidates_is_unknown():
    listed = ["tests/test_a.py", "pkg/tests/test_a.py", "tests/test_b.py"]
    assert rn._repo_path(listed, "tests/test_a.py", False) is None
    assert rn._repo_path(listed, "tests/test_b.py", False) == "tests/test_b.py"
    assert rn._repo_path(listed, "tests/test_a.py", True) == "tests/test_a.py"
    # not in the repo as written: the one file that ends alike can be another package's
    assert rn._repo_path(["pkg/tests/test_a.py"], "tests/test_a.py", False) is None


@pytest.mark.parametrize("in_time,found", [(0, 0), (2, 1), (3, 1), (4, 2)])
def test_log_scan_ends_at_its_deadline_and_keeps_what_it_read(tmp_path, monkeypatch, in_time, found):
    """Each log costs two looks at the clock, one for the file and one for its line. The first look
    past the deadline ends the whole scan, not only the log it is in."""
    plans, looks = tmp_path / "_plans", []
    for name in ("one", "two", "three"):
        sibling(plans, name)
    monkeypatch.setattr(rn.time, "monotonic", lambda: looks.append(1) or (0 if len(looks) <= in_time else 100))
    pair = (ID, "tests/test_a.py")
    assert len(rn._other_plans(plans / "me", None, {pair}, 50).get(pair, [])) == found
    assert len(looks) == in_time + 1


def test_names_not_checked_in_time_count_as_the_plans_own():
    assert rn._names_own({"src/mod.py"}, ["other.py"], time.monotonic() + 600) is False
    assert rn._names_own({"src/mod.py"}, ["other.py"], time.monotonic() - 1) is True


def test_failed_note_write_leaves_the_brief_whole(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.main_moves()
    before = []
    replace = os.replace

    def full_disk(src, dst):
        if str(dst).endswith("feedback.md"):
            before.append(Path(dst).read_text())
            raise OSError("disk full")
        return replace(src, dst)

    monkeypatch.setattr(rn.rsi.os, "replace", full_disk)
    out, brief = w.fail()
    assert before == [brief] and "AssertionError: boom" in brief and HEAD not in brief
    assert "outside_test" not in out and w.events("rework_note")[0]["tests"][0]["noted"] is False
    assert w.events("rework_note_error")[0]["where"] == "append"


@pytest.mark.parametrize("part,limit", [("facts", "TOTAL_SECONDS"), ("check", "CHECK_SECONDS")])
def test_a_part_that_hangs_ends_at_its_limit_and_keeps_the_rework(tmp_path, monkeypatch, part, limit):
    w = World(tmp_path)
    w.main_moves()
    release = threading.Event()
    monkeypatch.setattr(rn, limit, 1 if part == "check" else -4)      # facts get 5 s more
    monkeypatch.setattr(*((egress, "_text_hit") if part == "check" else (rn, "_facts")),
                        lambda *a: release.wait(600))
    try:
        out, brief = w.fail()
    finally:
        release.set()
    assert "AssertionError: boom" in brief and HEAD not in brief and "outside_test" not in out
    assert w.events("rework_note_error")[0]["error"] == "_OutOfTime"


def test_a_log_that_breaks_after_the_note_is_written_keeps_the_result(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.main_moves()
    log = rn.rsi.log_event

    def broken(plan_dir, event, **fields):
        if event.startswith("rework_note"):
            raise ValueError("broken log")
        return log(plan_dir, event, **fields)

    monkeypatch.setattr(rn.rsi, "log_event", broken)
    out, brief = w.fail()
    assert HEAD in brief and out["outside_test"][0]["test"] == ID


def test_what_is_read_before_the_decision_has_a_size_limit(tmp_path):
    gates, state = [{"name": "redx", "kind": "argv"}], {}
    rn.record(tmp_path, "s01", state, "redx", LOCAL + "\n" + "x" * rn.MAX_TEXT, gates)
    assert not state
    rn.record(tmp_path, "s01", state, "redx", "", gates, [[f"a.b::t{i}", "a/b.py"] for i in range(5000)])
    assert len(state["test_failures"]["1"]["redx"]["tests"]) == rn.MAX_TESTS


def test_git_past_its_limit_can_remove_its_lock_file(tmp_path, monkeypatch):
    """A lock file that stays would stop the plan's next commit or fetch."""
    lock, started = tmp_path / "index.lock", tmp_path / "started"
    (tmp_path / "git").write_text(
        f"#!/bin/sh\ntrap 'rm \"{lock}\"; exit 1' TERM\ntouch \"{lock}\" \"{started}\"\n"
        "while :; do sleep 0.1; done\n")
    (tmp_path / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(rn.mt, "GRACE_SECONDS", 60)
    for limit in (1, 4, 16, 64):        # a busy machine can need more than 1 s to start the script
        assert RUN_GIT(tmp_path, ["status"], limit) == (None, "")
        if started.exists():
            break
    assert started.exists() and not lock.exists()


def test_main_tip_without_time_left_runs_no_git_past_the_budget(monkeypatch):
    budgets = []
    monkeypatch.setattr(rn.mt, "run_git", lambda tree, args, timeout: budgets.append(timeout) or (None, ""))
    rn.mt.main_tip("x", "main", 0)
    assert len(budgets) == 2 and max(budgets) <= 0


def test_broken_run_log_does_not_escape_the_note(tmp_path, monkeypatch):
    def broken(*a, **k):
        raise ValueError("broken log")

    monkeypatch.setattr(rn.rsi, "log_event", broken)
    monkeypatch.setattr("builtins.print", broken)     # a closed stderr
    rn.record(tmp_path, "s01", {}, "redx", LOCAL, [{"name": "redx", "kind": "argv"}])


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_an_edit_that_git_status_does_not_show_counts_as_changed(tmp_path, flag):
    w = World(tmp_path)
    w.main_moves()
    git(w.root, "update-index", flag, "tests/test_a.py")
    (w.root / "tests/test_a.py").write_text("edit\n")
    out, brief = w.fail()
    assert HEAD not in brief and "outside_test" not in out
    assert w.events("rework_note")[0]["tests"][0]["by_plan"] is True


def test_a_long_list_records_only_what_the_brief_holds_and_keeps_the_stale_line(tmp_path):
    ids = [f"tests/test_a.py::test_{n}_" + "y" * 200 for n in range(30)]
    w = World(tmp_path, output="\n".join(f"FAILED {i} - boom" for i in ids))
    w.main_moves()
    git(w.root, "fetch", "-q", "origin")
    git(w.root, "remote", "set-url", "origin", str(tmp_path / "gone"))
    out, brief = w.fail()
    note = brief[brief.index(HEAD):]
    sent = [i for i in ids if f"- {i}: " in note]
    assert 0 < len(sent) < len(ids) and "The fetch of main failed" in note
    assert [t["test"] for t in out["outside_test"]] == sent
    assert [t["id"] for t in w.events("rework_note")[0]["tests"] if t["noted"]] == sent


# The text of a local gate names a file relative to a folder that nothing states. Each case: the gate's folder,
# then what else the plan worktree holds. In every one the printed path can mean a file other than the root one.
@pytest.mark.parametrize("cwd,steps", [
    ("pkg2", "mkdir pkg2"),                                           # the test is missing in the gate's folder
    ("tests", "true"),
    (None, "mkdir -p pkg2/tests; echo p >pkg2/tests/test_a.py; echo pkg2/ >>.git/info/exclude"),   # ignored
    (None, "git init -q vendor; mkdir vendor/tests; echo p >vendor/tests/test_a.py; echo vendor/ >>.git/info/exclude"),  # a nested repo
    (None, "git update-index --add --cacheinfo 160000,$(git rev-parse HEAD),sub; mkdir sub"),      # a submodule
])
def test_a_local_path_that_can_mean_another_file_gets_no_note(tmp_path, cwd, steps):
    w = World(tmp_path, cwd=cwd)
    w.main_moves()
    subprocess.run(["/bin/sh", "-ec", steps], cwd=w.root, check=True, capture_output=True)
    out, brief = w.fail()
    assert HEAD not in brief and "outside_test" not in out
    assert w.events("rework_note")[0]["tests"][0]["repo_file"] is None


def test_an_ignored_root_file_gets_no_note(tmp_path):
    """git cannot say whether this plan changed it."""
    w = World(tmp_path, output="FAILED local/test_b.py::t - boom")
    sibling(w.plan.parent, "other-plan", file="local/test_b.py", event="gate_remote")
    (w.root / "local").mkdir()
    (w.root / "local/test_b.py").write_text("b\n")
    (w.root / ".git/info/exclude").write_text("local/\n")
    assert HEAD not in w.fail()[1]


@pytest.mark.parametrize("cwd", [".", None])
def test_a_gate_at_the_top_with_unrelated_ignored_files_keeps_its_note(tmp_path, cwd):
    w = World(tmp_path, cwd=cwd)
    w.main_moves()
    (w.root / "build").mkdir()
    (w.root / "build/out.py").write_text("x\n")
    (w.root / ".git/info/exclude").write_text("build/\n")
    assert HEAD in w.fail()[1]
