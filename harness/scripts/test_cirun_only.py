"""`only` and `before_push`: what may leave this machine (cirun_only.py)."""
import json

import subprocess

import pytest

import cirun_only
from cirun_lib import Fail
from cirun_testkit import TARGETS, Env, sh

LIMIT = {"only": ["tests", "code/a.py", "not-there-yet", "!*.md"]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    for name in ("tests/t é.py", "tests/sub/README.md", "tests-private/p.txt", "code/a.py", "code/b.py", "docs/plan.md"):
        e.write(name, f"{name}\n")
    return e


def settings(env, push=True, **keys):
    """main gets the target file with these keys; with push=False only the folder does."""
    env.write(".claude/cirun-targets.json", json.dumps({**TARGETS, **keys}))
    sh(env.top, "git", "add", "-A")
    sh(env.top, "git", "commit", "-q", "-m", "settings")
    if push:
        sh(env.top, "git", "push", "-q", "origin", "main")
    env.pass_run()


def sent(env, capsys, monkeypatch):
    """Run once. (exit, reason, files of the snapshot, its parents) at the moment of the push."""
    seen = []
    real = cirun_only.L.run

    def spy(cmd, *a, **k):
        if cmd[:2] == ["git", "push"] and "--delete" not in cmd and not seen:
            sha = cmd[-1].split(":")[0]
            seen.extend((set(sh(env.top, "git", "ls-tree", "-r", "-z", "--name-only", sha).strip("\0").split("\0")),
                         sh(env.top, "git", "log", "-1", "--format=%P", sha), sha))
        return real(cmd, *a, **k)

    monkeypatch.setattr(cirun_only.L, "run", spy)
    code, out, err = env.cirun(capsys, "--target", "default")
    return code, out["reason"], seen, err


def test_only_the_listed_files_leave_and_no_history(env, capsys, monkeypatch):
    settings(env, **LIMIT)
    env.write("code/a.py", "changed\n")
    before = env.snap()
    code, reason, (files, parents, sha), err = sent(env, capsys, monkeypatch)
    assert (code, reason) == (0, "passed"), err
    assert files == {"tests/t é.py", "code/a.py", ".claude/cirun-targets.json", ".github/workflows/cirun.yml"}
    assert parents == "" and sh(env.top, "git", "show", f"{sha}:code/a.py") == "changed"
    assert env.snap() == before and env.ledgers()[0]["sha"] == sha


@pytest.mark.parametrize("stay", ["!tests/sub", "!tests/sub/", "!*/sub", "!tests/s*"])
def test_an_excluded_folder_keeps_everything_in_it(env, capsys, monkeypatch, stay):
    settings(env, only=["tests", stay])
    files = sent(env, capsys, monkeypatch)[2][0]
    assert "tests/t é.py" in files and "tests/sub/README.md" not in files


def test_a_repository_without_the_keys_sends_what_it_sent_before(env, capsys, monkeypatch):
    settings(env)
    code, _, (files, parents, _), err = sent(env, capsys, monkeypatch)
    assert code == 0 and "docs/plan.md" in files and parents == sh(env.top, "git", "rev-parse", "HEAD"), err


def test_a_branch_cannot_widen_the_limit(env, capsys, monkeypatch):
    settings(env, **LIMIT)
    settings(env, push=False, only=["tests", "docs"])
    assert "docs/plan.md" not in sent(env, capsys, monkeypatch)[2][0]


def test_a_branch_cannot_drop_the_limit(env, capsys, monkeypatch):
    settings(env, **LIMIT)
    settings(env, push=False)
    assert "docs/plan.md" not in sent(env, capsys, monkeypatch)[2][0]


@pytest.mark.parametrize("keys", [LIMIT, {"before_push": ["true"]}])
def test_nothing_leaves_before_the_default_branch_has_the_limit(env, capsys, monkeypatch, keys):
    settings(env, push=False, **keys)
    assert sent(env, capsys, monkeypatch)[:3] == (75, "snapshot_refused", [])


def test_the_check_of_the_repository_reads_the_finished_snapshot(env, capsys, monkeypatch):
    env.write("tests/check.sh", 'git ls-tree -r --name-only "$1" > seen.txt; echo "file 3, line 1"; grep -q docs seen.txt\n')
    settings(env, **LIMIT, before_push=["sh", "tests/check.sh"])
    code, reason, pushed, err = sent(env, capsys, monkeypatch)
    assert (code, reason, pushed) == (75, "snapshot_refused", []) and "file 3, line 1" in err
    assert "code/a.py" in (env.top / "seen.txt").read_text()
    settings(env, before_push=["sh", "tests/check.sh"])  # the whole tree has docs: this check passes
    assert sent(env, capsys, monkeypatch)[0] == 0


def test_a_check_that_cannot_start_stops_the_push(env, capsys, monkeypatch):
    settings(env, before_push=[".venv/bin/python", "x.py"])
    assert sent(env, capsys, monkeypatch)[:3] == (75, "snapshot_refused", [])


@pytest.mark.parametrize("keys", [{"only": v} for v in ([], None, "tests", ["."], ["/etc"], ["tests/../docs"], ["./"], ["/"], [""], [1], ["!*.md"], ["tests", "!"])]
                         + [{"before_push": v} for v in ([], None, "check.py", [""])])
def test_a_wrong_value_never_reads_as_no_limit(keys):
    with pytest.raises(Fail) as e:
        cirun_only.rules(json.dumps(keys))
    assert (e.value.code, e.value.reason) == (2, "bad_target_file")


def test_a_git_error_never_reads_as_no_limit(env):
    with pytest.raises(RuntimeError):
        cirun_only._at(str(env.top), "no-such-ref")


@pytest.mark.parametrize("name", ["docs/x.test.ts", "docs/__tests__/x.js", "docs/check.bats", "docs/notes.txt",
                                  "setup.cfg", "pyproject.toml", "pytest.ini", "pytest.toml", ".pytest.toml", "tox.ini"])
def test_a_new_test_outside_the_list_keeps_the_run_here(env, name):
    settings(env, **LIMIT)
    sh(env.top, "git", "clean", "-qfd")
    env.write(name, "x\n")
    assert cirun_only.new_files_that_count(str(env.top)) == ([] if name.endswith(".txt") else [name])


@pytest.mark.parametrize("holder", ["pytest.ini", "pytest.toml", ".claude/plan-execute-verify.json"])
def test_doctest_glob_makes_every_new_file_count(env, holder):
    settings(env, **LIMIT)
    sh(env.top, "git", "clean", "-qfd")
    env.write(holder, "pytest --doctest-glob=*.txt\n")
    env.write("docs/guide.txt", "x\n")
    assert "docs/guide.txt" in cirun_only.new_files_that_count(str(env.top))


def test_a_failed_search_for_doctest_glob_raises(env, monkeypatch):
    settings(env, **LIMIT)
    real = cirun_only.L.run
    monkeypatch.setattr(cirun_only.L, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 128, "", "boom")
                        if argv[:2] == ["git", "grep"] else real(argv, **kw))
    with pytest.raises(RuntimeError):
        cirun_only.new_files_that_count(str(env.top))
