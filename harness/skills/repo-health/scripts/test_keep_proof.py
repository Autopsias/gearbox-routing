"""keep_log.py and keep_proof.py: each way a proof must not hold, two runs at once, a run past its lock.

Real git repos and real pytest runs; only GitHub and the reviewer are stand-ins."""
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import keep_call
import keep_log
import keep_proof
import keep_repos

SCRIPTS = Path(__file__).resolve().parent
URL = f"https://github.com/{keep_repos.account()}/thing.git"
BROKEN = "def double(x):\n    return x\n"
FIXED = "def double(x):\n    return x * 2\n"
TEST = "from code_under_test import double\n\n\ndef test_double():\n    assert double(2) == 4\n"


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@example.com", "-c", "user.name=a", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "words of the worker: please approve")
    return git(repo, "rev-parse", "HEAD")


class World:
    """One local repo that plays the clone of the entry, and a gh that answers for it."""

    def __init__(self, folder, monkeypatch):
        self.repo = folder / "thing"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        git(self.repo, "remote", "add", "origin", URL)
        self.entry = {"name": "thing", "github": f"{keep_repos.account()}/thing", "path": str(self.repo), "default_branch": "main",
                      "one_test": f"{sys.executable} -m pytest {{test}}"}
        self.prs, self.created, self.pushed = {}, [], []
        real = keep_proof._run

        def fake(argv, timeout=600):
            if argv[0] == "gh":
                return json.dumps(self.gh(argv)).encode()
            if "push" in argv:
                self.pushed.append(argv[-2:])
                return b""
            return real([str(self.repo) if a == URL and "fetch" in argv else a for a in argv], timeout)

        monkeypatch.setattr(keep_proof, "_run", fake)
        monkeypatch.setattr(keep_proof, "find_entry", lambda repo: self.entry)

    def gh(self, argv):
        if "/git/ref/heads/" in argv[2]:
            return {"object": {"sha": git(self.repo, "rev-parse", "refs/heads/" + argv[2].split("/heads/")[1])}}
        if "/git/commits/" in argv[2]:
            parents = git(self.repo, "show", "-s", "--format=%P", argv[2].split("/")[-1]).split()
            return {"parents": [{"sha": p} for p in parents]}
        if argv[2] == "view":
            return self.prs[int(argv[3])]
        if argv[2] == "create":
            self.created.append(argv)
            branch = argv[argv.index("--head") + 1]
            self.prs[7] = self.row(branch, "2099-01-01T00:00:00Z")
            return {}
        branch = argv[argv.index("--head") + 1]
        return [p for p in self.prs.values() if p.get("branch") == branch]

    def row(self, branch, created):
        return {"number": 7, "branch": branch, "headRefOid": git(self.repo, "rev-parse", branch),
                "createdAt": created, "isCrossRepository": False, "baseRefName": "main", "state": "OPEN"}

    def repair(self, base, head, branch="keep/fix"):
        first = commit(self.repo, {"README.md": "thing\n", **base})
        git(self.repo, "checkout", "-qb", branch)
        second = commit(self.repo, head)
        git(self.repo, "checkout", "-q", "main")
        # as on GitHub, baseRefOid stays at this commit when main moves on
        self.prs[1] = {"state": "OPEN", "baseRefName": "main", "baseRefOid": first, "headRefOid": second,
                       "isCrossRepository": False}


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def proof(world, base=None, head=None, test="test_code.py::test_double", **kw):
    world.repair(base or {"code_under_test.py": BROKEN}, head or {"code_under_test.py": FIXED, "test_code.py": TEST})
    return keep_proof.prove(world.entry, 1, test, **kw)


def test_a_real_repair_holds(world):
    found = proof(world)
    assert found["holds"], found["reason"]


def test_an_assertion_in_a_helper_of_the_test_file_holds(world):
    body = TEST.replace("    assert double(2) == 4\n", "    check()\n\n\ndef check():\n    assert double(2) == 4\n")
    found = proof(world, head={"code_under_test.py": FIXED, "test_code.py": body})
    assert found["holds"], found["reason"]


@pytest.mark.parametrize("base, head, why", [
    (FIXED + "\n", {"code_under_test.py": FIXED, "test_code.py": TEST}, "did not fail by its own assertion"),
    (BROKEN, {"code_under_test.py": BROKEN + "\n", "test_code.py": TEST}, "on the head the test did not pass"),
    ("def double(x):\n    assert x > 9, 'raised by production'\n    return x\n",
     {"code_under_test.py": FIXED, "test_code.py": TEST}, "outside the test file"),
    ("\n", {"code_under_test.py": FIXED, "test_code.py": TEST}, "did not run"),
    (BROKEN, {"code_under_test.py": FIXED, "test_code.py": TEST.replace("test_double", "test_other")},
     "did not run"),
    (BROKEN, {"code_under_test.py": FIXED,
              "test_code.py": "import pytest\n" + TEST.replace("def test_", "@pytest.mark.skip\ndef test_")},
     "did not fail by its own assertion"),
    (BROKEN, {"code_under_test.py": FIXED}, "adds no line"),
])
def test_a_false_proof_fails_for_its_own_reason(world, base, head, why):
    found = proof(world, {"code_under_test.py": base}, head)
    assert not found["holds"] and why in found["reason"], found["reason"]


PRODUCTION_ASSERTS = "def double(x):\n    assert x > 9, 'raised by production'\n    return x\n"


@pytest.mark.parametrize("module, source", [
    ("Engine", PRODUCTION_ASSERTS),                                     # a path that starts like pytest's own text
    ("E", PRODUCTION_ASSERTS),
    ("hidden", PRODUCTION_ASSERTS.replace("    assert", "    __tracebackhide__ = True\n    assert")),
])
def test_a_production_assertion_is_refused_whatever_the_report_text_shows(world, module, source):
    body = TEST.replace("code_under_test", module)
    found = proof(world, {f"{module}.py": source}, {f"{module}.py": FIXED, "test_code.py": body})
    assert not found["holds"] and "outside the test file" in found["reason"], found["reason"]


def test_a_test_cannot_add_its_own_raise_place(world):
    body = ("from code_under_test import double\n\n\ndef test_double(record_property):\n"
            "    record_property('keep_raised', 'x')\n    assert double(2) == 4\n")
    found = proof(world, {"code_under_test.py": PRODUCTION_ASSERTS}, {"code_under_test.py": FIXED, "test_code.py": body})
    assert not found["holds"] and "outside the test file" in found["reason"], found["reason"]


def test_only_an_assert_or_raise_line_of_the_test_file_is_its_own(tmp_path):
    test = tmp_path / "test_a.py"
    test.write_text("check()\nassert (1\n        == 2)\n")
    lines = keep_proof._own_lines(test.read_bytes())

    def place(line, path=test):
        return [json.dumps([str(path), line])]

    assert keep_proof._own_assertion(place(3), test, lines)
    for values in (place(1), place(2, "test_a.py"), place(2, tmp_path / "other.py"), [], place(2) * 2, ["x"], ["[1]"]):
        assert not keep_proof._own_assertion(values, test, lines), values


def test_the_proof_tests_the_base_as_it_is_now(world):
    """Main got the same fix after the branch began, so the test does not fail there any more."""
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": TEST})
    start = git(world.repo, "rev-parse", "main")
    tip = commit(world.repo, {"code_under_test.py": FIXED})
    found = keep_proof.prove(world.entry, 1, "test_code.py::test_double")
    assert not found["holds"] and "did not fail by its own assertion" in found["reason"], found["reason"]
    assert (found["base"], found["merge_base"]) == (tip, start)


def test_what_main_got_later_is_in_the_base_and_not_in_the_change(world):
    seen = []
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": TEST})
    tip = commit(world.repo, {"later.py": "later = 1\n"})
    proved = keep_proof.prove(world.entry, 1, "test_code.py::test_double")
    read = keep_proof.review(world.entry, 1, "task", ask=lambda p: seen.append(p) or keep_proof.APPROVE)
    assert proved["holds"] and read["approved"] and proved["base"] == read["base"] == tip
    assert "code_under_test.py" in seen[0] and "later" not in seen[0]


def test_a_merged_request_is_proved_on_the_commit_it_was_merged_onto(world):
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": TEST})
    onto = commit(world.repo, {"later.py": "later = 1\n"})
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merge", "keep/fix")
    world.prs[1] |= {"state": "MERGED", "mergeCommit": {"oid": git(world.repo, "rev-parse", "main")}}
    found = keep_proof.prove(world.entry, 1, "test_code.py::test_double")
    assert found["holds"] and found["base"] == onto, found["reason"]


def test_a_request_to_another_branch_is_not_judged(world):
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": TEST})
    world.prs[1]["baseRefName"] = "keep/fix"
    found = keep_proof.prove(world.entry, 1, "test_code.py::test_double")
    assert not found["holds"] and "does not merge into main" in found["reason"]


def test_a_request_from_a_fork_never_runs(world, monkeypatch):
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": TEST})
    world.prs[1]["isCrossRepository"] = True
    monkeypatch.setattr(keep_proof, "one_run", lambda *a, **k: pytest.fail("the code of a stranger ran"))
    found = keep_proof.prove(world.entry, 1, "test_code.py::test_double")
    assert not found["holds"] and "fork" in found["reason"]


def test_the_tested_code_sees_no_login(world, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "x")
    monkeypatch.setenv("SOME_SERVICE_KEY", "x")
    test = TEST + """

def test_login():
    import os
    assert double(2) == 4 and not {"GH_TOKEN", "SOME_SERVICE_KEY"} & set(os.environ)
"""
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED, "test_code.py": test})
    found = keep_proof.prove(world.entry, 1, "test_code.py::test_login")
    assert found["holds"], found["reason"]


def test_a_timeout_is_no_proof(world):
    slow = "import time\n\n\ndef test_double():\n    time.sleep(60)\n"
    found = proof(world, head={"code_under_test.py": FIXED, "test_code.py": slow}, timeout=3)
    assert not found["holds"] and "longer than 3 s" in found["reason"]


@pytest.mark.parametrize("one_test, why", [(None, "no one_test"), ("bash {test}", "no report reader")])
def test_a_repo_without_a_usable_one_test_has_no_proof(world, one_test, why):
    world.entry["one_test"] = one_test
    found = proof(world)
    assert not found["holds"] and why in found["reason"]


@pytest.mark.parametrize("test", ["test_code.py", "../x.py::test_double", "/x.py::test_double", "-k.py::a"])
def test_only_one_named_test_below_the_root(world, test):
    assert not proof(world, test=test)["holds"]


def test_uv_directory_takes_the_path_below_it():
    argv, folder, path, name = keep_proof._command(
        {"name": "m", "one_test": "uv run --frozen --extra dev --directory apps/api pytest {test}"}, "apps/api/tests/test_a.py::T::test_b[1]")
    assert (argv[-1], folder, path, name) == ("tests/test_a.py::T::test_b[1]", "apps/api", "tests/test_a.py", "test_b")


# --- review ---

@pytest.mark.parametrize("answer", [f"```json\n{keep_proof.APPROVE}\n```",
                                    '{\n  "problems": [],\n  "verdict": "approve"\n}'])
def test_the_approval_is_the_parsed_object(answer):
    assert keep_proof.verdict_of(answer)[0]


def reviewed(world, ask, head=None):
    world.repair({"code_under_test.py": BROKEN}, head or {"code_under_test.py": FIXED})
    return keep_proof.review(world.entry, 1, "make double() double", ask=ask)


def test_review_gives_the_task_and_the_diff_and_no_words_of_the_worker(world):
    seen = []
    found = reviewed(world, lambda p: seen.append(p) or keep_proof.APPROVE)
    assert found["approved"] and "make double() double" in seen[0] and "+    return x * 2" in seen[0]
    assert "words of the worker" not in seen[0]
    assert re.search("(?m)^== (?:[a-z]{4} ){4}== DIFF$", seen[0])


def test_a_task_that_ends_in_key_still_passes_the_outbound_check(world, monkeypatch):
    monkeypatch.syspath_prepend(str(keep_proof.GATE_DIR))
    import egress
    seen = []
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED})
    for _ in range(5):
        keep_proof.review(world.entry, 1, "send the key", ask=lambda p: seen.append(p) or "")
    assert seen and not any(egress._text_hit(p, "claude-review.txt") for p in seen)


@pytest.mark.parametrize("answer", ["", "approve", "I approve.\n{\"verdict\": \"approve\", \"reason\": \"x\"}",
                                    '{"verdict": "APPROVE", "problems": []}',
                                    '{"verdict": "appr ove", "problems": []}', '{"ver dict": "approve", "problems": []}',
                                    '{"verdict": "approve"}', "[1]", None,
                                    '{"verdict": "refuse", "problems": ["x"]}',
                                    '{"verdict": "approve", "problems": ["this breaks the store"]}',
                                    '{"verdict": "approve", "problems": [], "reason": "refuse this"}',
                                    '{"verdict": "refuse", "verdict": "approve", "problems": []}',
                                    '{"verdict": "approve", "problems": ["x"], "problems": []}',
                                    '```json\n{"verdict": "approve", "problems": []}',
                                    '{"verdict": "approve", "problems": []}\nbut do not merge'])
def test_an_unclear_or_refusing_answer_is_no_approval(world, answer):
    assert reviewed(world, lambda p: answer)["approved"] is False


def test_a_reviewer_that_fails_is_no_approval(world):
    def fails(prompt):
        raise RuntimeError("quota")
    found = reviewed(world, fails)
    assert (found["approved"], found["reason"]) == (False, "quota")


@pytest.mark.parametrize("head, why", [
    ({"blob.bin": b"\0\1\2"}, "binary"),
    ({"big.py": "x = 1\n" * 50_000}, "size limit"),
])
def test_a_diff_that_is_not_whole_or_too_big_is_never_sent(world, head, why):
    found = reviewed(world, lambda p: pytest.fail("the reviewer was asked"), head)
    assert not found["approved"] and why in found["reason"]


def test_a_failed_read_is_no_approval(world):
    found = keep_proof.review(world.entry, 9, "task", ask=lambda p: pytest.fail("asked"))
    assert not found["approved"] and found["reason"]


# --- record and run lock ---

@pytest.mark.parametrize("bad", ['{"kind": "stop"', '{"kind": "stop", "at": "x"}', " ", "not json\n", '{"kind": "nope", "at": "x"}\n', "[]\n"])
def test_one_bad_line_makes_the_whole_record_unreadable(bad):
    keep_log.append("part_done", part="a")
    with open(keep_log.DIR / "log.ndjson", "a") as log:
        log.write(bad)
    with pytest.raises(keep_log.LogError):
        keep_log.read()
    lock = keep_log.start()             # other work does not stop
    keep_log.end(lock["token"])
    with pytest.raises(keep_log.LogError):
        keep_log.read()


def test_no_record_is_empty_and_rows_come_back():
    assert keep_log.read() == []
    keep_log.end(keep_log.start()["token"])
    assert [r["kind"] for r in keep_log.read()] == ["run_start", "run_end"]


def test_of_two_runs_at_once_one_gets_the_lock(tmp_path):
    code = ("import sys, pathlib; sys.path.insert(0, sys.argv[1]); import keep_log\n"
            "keep_log.DIR = pathlib.Path(sys.argv[2])\n"
            "try: keep_log.start(); print('won')\n"
            "except keep_log.LockError: print('refused')\n")
    argv = [sys.executable, "-c", code, str(SCRIPTS), str(keep_log.DIR)]
    both = [subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) for _ in range(6)]
    assert sorted(p.communicate()[0].strip() for p in both) == ["refused"] * 5 + ["won"]


def test_a_run_past_its_lock_is_refused(world, monkeypatch):
    token = keep_log.start()["token"]
    later = keep_log.now() + keep_log.LIFE + timedelta(seconds=1)
    monkeypatch.setattr(keep_log, "now", lambda: later)
    for act in (lambda: keep_log.check(token), lambda: keep_log.end(token),
                lambda: keep_proof.open_repair(token, "thing", "keep/fix", world.repo)):
        with pytest.raises(keep_log.LockError, match="ended"):
            act()
    assert not world.pushed
    keep_log.start()                    # the end freed the lock


@pytest.mark.parametrize("take_over", [False, True])
def test_no_run_starts_while_a_command_of_the_last_one_works(monkeypatch, take_over):
    token = keep_log.start()["token"]
    with keep_log.running(token):
        later = keep_log.now() + keep_log.LIFE + timedelta(seconds=1)
        monkeypatch.setattr(keep_log, "now", lambda: later)
        with pytest.raises(keep_log.LockError, match="still working"):
            keep_log.start(take_over)
    assert keep_log.start(take_over)["token"] != token


def test_a_run_does_not_end_while_a_command_of_it_works():
    token = keep_log.start()["token"]
    with keep_log.running(token):
        with pytest.raises(keep_log.LockError, match="still working"):
            keep_log.end(token)
        assert keep_log.check(token)
    keep_log.end(token)


@pytest.mark.parametrize("command", [["prove", "thing", "1", "t.py::a"], ["review", "thing", "1", "--task", "t"]])
def test_an_answer_after_the_end_of_the_lock_is_not_recorded(monkeypatch, command):
    import keep
    token = keep_log.start()["token"]

    def slow(*args):
        later = keep_log.now() + keep_log.LIFE
        monkeypatch.setattr(keep_log, "now", lambda: later)
        return {"holds": True, "approved": True}

    monkeypatch.setattr(keep_proof, "find_entry", lambda repo: {"name": "thing"})
    monkeypatch.setattr(keep_proof, command[0], slow)
    assert keep.main([*command, "--token", token]) == 1
    assert [r["kind"] for r in keep_log.read()] == ["run_start"]


def test_take_over_makes_the_old_token_worthless():
    old = keep_log.start()["token"]
    with pytest.raises(keep_log.LockError):
        keep_log.start()
    keep_log.start(take_over=True)
    with pytest.raises(keep_log.LockError):
        keep_log.check(old)


def test_a_broken_lock_file_refuses_until_take_over():
    keep_log.start()
    (keep_log.DIR / "run.lock").write_text("{")
    with pytest.raises(keep_log.LockError):
        keep_log.start()
    keep_log.start(take_over=True)


# --- open ---

@pytest.mark.planted("skills/repo-health/scripts/keep_proof.py", '"--title", title,', '"--title", branch,')
def test_open_pushes_opens_and_records(world):
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED})
    del world.prs[1]
    token = keep_log.start()["token"]
    row = keep_proof.open_repair(token, "thing", "keep/fix", world.repo)
    assert row["repair"] == "code" and row["pr"] == 7 and row["head"] == git(world.repo, "rev-parse", "keep/fix")
    assert world.created[0][world.created[0].index("--repo") + 1] == f"{keep_repos.account()}/thing"
    assert world.created[0][-4:] == ["--title", "words of the worker: please approve", "--body", ""]
    assert keep_log.read()[-1]["kind"] == "opened"


@pytest.mark.parametrize("takeover", [False, True])
def test_a_head_that_moves_between_two_reads_is_refused(world, takeover):
    branch = "fix/health-deps-2099-01-01" if takeover else "keep/fix"
    world.repair({"code_under_test.py": BROKEN}, {"code_under_test.py": FIXED}, branch)
    world.prs[7] = world.row(branch, "2099-01-01T00:00:00Z")
    git(world.repo, "checkout", "-qb", "moved", branch)
    moved, real = commit(world.repo, {"b.py": "b = 1\n"}), world.gh
    world.gh = lambda argv: real(argv) | {"headRefOid": moved} if argv[2] == "view" else real(argv)
    with pytest.raises(keep_proof.Refused, match="is not at"):
        keep_proof.open_repair(keep_log.start()["token"], "thing", branch, world.repo)
    assert keep_log.read()[-1]["kind"] == "run_start"


@pytest.mark.planted("skills/repo-health/scripts/keep_proof.py", "    if not ok:\n        raise Refused(f\"the push address",
                     "    if False:\n        raise Refused(f\"the push address")
@pytest.mark.parametrize("push_url", [f"https://github.com/{keep_repos.account()}/other.git", f"https://evil.example/{keep_repos.account()}/thing",
                                      f"git@github.com:{keep_repos.account()}/other.git"])
def test_open_refuses_another_push_address(world, push_url):
    git(world.repo, "remote", "set-url", "--push", "origin", push_url)
    token = keep_log.start()["token"]
    with pytest.raises(keep_proof.Refused, match="push address"):
        keep_proof.open_repair(token, "thing", "keep/fix", world.repo)
    assert not world.pushed


@pytest.mark.parametrize("name", ["public-copy", "your-github-user/public-copy", "nothing"])
def test_an_excluded_or_unknown_repo_has_no_entry(name):
    with pytest.raises(keep_proof.Refused):
        keep_proof.find_entry(name)


@pytest.mark.parametrize("branch", ["main", "fix/x", "keep/a:main", "+keep/a"])
def test_open_takes_only_keep_branches(world, branch):
    token = keep_log.start()["token"]
    with pytest.raises(keep_proof.Refused, match="keep/"):
        keep_proof.open_repair(token, "thing", branch, world.repo)


@pytest.mark.parametrize("created, ok", [("2099-01-01T00:00:00Z", True), ("2020-01-01T00:00:00Z", False)])
def test_open_takes_over_the_health_request_of_this_run_only(world, created, ok):
    branch = "fix/health-deps-2099-01-01"
    world.repair({"uv.lock": "a\n"}, {"uv.lock": "b\n"}, branch)
    world.prs[7] = world.row(branch, created)
    token = keep_log.start()["token"]
    if ok:
        assert keep_proof.open_repair(token, "thing", branch, world.repo)["repair"] == "update"
    else:
        with pytest.raises(keep_proof.Refused):
            keep_proof.open_repair(token, "thing", branch, world.repo)
    assert not world.pushed and not world.created


MIDNIGHT = ("skills/repo-health/scripts/keep_proof.py", ".replace(hour=0, minute=0, second=0, microsecond=0)")


@pytest.mark.parametrize("early, ok", [
    pytest.param(timedelta(0), True, id="midnight", marks=pytest.mark.planted(*MIDNIGHT, "")),
    pytest.param(timedelta(seconds=1), False, id="day before", marks=pytest.mark.planted(*MIDNIGHT, ".replace(year=2000)")),
])
def test_open_takes_over_a_health_request_made_before_the_lock_on_the_same_day(world, early, ok):
    branch = "fix/health-deps-2099-01-01"
    world.repair({"uv.lock": "a\n"}, {"uv.lock": "b\n"}, branch)
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    world.prs[7] = world.row(branch, (midnight - early).isoformat())
    token = keep_log.start()["token"]
    if ok:
        assert keep_proof.open_repair(token, "thing", branch, world.repo)["pr"] == 7
    else:
        with pytest.raises(keep_proof.Refused, match="on the day"):
            keep_proof.open_repair(token, "thing", branch, world.repo)


@pytest.fixture
def note(tmp_path, monkeypatch):
    """(repo of the owner, clone with a repair on keep/doc, head) of a repo without GitHub. The pushes are real."""
    owner, clone = tmp_path / "owner", tmp_path / "clone"
    subprocess.run(["git", "init", "-q", "-b", "main", str(owner)], check=True)
    commit(owner, {"a.md": "one\n"})
    subprocess.run(["git", "clone", "-q", str(owner), str(clone)], check=True)
    git(clone, "checkout", "-qb", "keep/doc")
    monkeypatch.setattr(keep_proof, "find_entry",
                        lambda r: {"name": "n", "github": None, "path": str(owner), "default_branch": "main"})
    return owner, clone, commit(clone, {"a.md": "two\n"})


def open_note(clone):
    return keep_proof.open_repair(keep_log.start()["token"], "n", "keep/doc", clone)


def test_a_branch_note_adds_a_branch_and_changes_no_file(note):
    owner, clone, head = note
    (owner / "a.md").write_text("work of the owner\n")
    row = open_note(clone)
    assert (row["repair"], row["pr"], git(owner, "rev-parse", "keep/doc")) == ("document", None, head)
    assert (owner / "a.md").read_text() == "work of the owner\n" and git(owner, "branch", "--show-current") == "main"


def test_a_branch_that_the_owner_has_checked_out_is_not_changed(note):
    owner, clone, _ = note
    git(owner, "checkout", "-qb", "keep/doc")
    git(owner, "config", "receive.denyCurrentBranch", "updateInstead")
    with pytest.raises(keep_proof.Refused, match="push"):
        open_note(clone)
    assert (owner / "a.md").read_text() == "one\n"


def test_the_pre_push_hook_of_the_clone_still_guards_the_push(note):
    owner, clone, _ = note
    hook = clone / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(keep_proof.Refused, match="push"):
        open_note(clone)
    assert not git(owner, "branch", "--list", "keep/*")


# --- no setting outside the change decides what git answers ---

def test_a_relative_push_address_is_refused(note, monkeypatch):
    owner, clone, _ = note
    git(clone, "remote", "set-url", "origin", "../owner")
    monkeypatch.chdir(clone)            # from here the address names the repo of the owner
    with pytest.raises(keep_proof.Refused, match="push address"):
        open_note(clone)
    assert not git(owner, "branch", "--list", "keep/*")


def test_a_relative_clone_folder_is_the_one_of_the_caller(note, monkeypatch):
    owner, clone, head = note
    monkeypatch.chdir(clone.parent)
    assert open_note("clone")["head"] == git(owner, "rev-parse", "keep/doc") == head


@pytest.mark.parametrize("key", ["insteadOf", "pushInsteadOf"])
@pytest.mark.parametrize("where", ["clone", "user"])
def test_a_rewritten_push_address_never_gets_the_push(note, tmp_path, monkeypatch, where, key):
    owner, clone, head = note
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "--bare", str(owner), str(other)], check=True)
    if where == "user":
        monkeypatch.setenv("HOME", str(tmp_path))
        subprocess.run(["git", "config", "--file", str(tmp_path / ".gitconfig"), f"url.{other}.{key}", str(owner)],
                       check=True)
        assert open_note(clone)["head"] == git(owner, "rev-parse", "keep/doc")
    else:
        git(clone, "config", f"url.{other}.{key}", str(owner))
        with pytest.raises(keep_proof.Refused, match="push address"):
            open_note(clone)
    assert not git(other, "branch", "--list", "keep/*")


def submodule_repair(world, ignored):
    """A change of one submodule commit, and of a file so that the diff is not empty."""
    first = commit(world.repo, {"a.py": "a = 1\n", ".gitmodules":
                                f'[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = {ignored}\n'})
    git(world.repo, "update-index", "--add", "--cacheinfo", f"160000,{first},sub")
    git(world.repo, "commit", "-qm", "sub")
    base = git(world.repo, "rev-parse", "HEAD")
    git(world.repo, "checkout", "-qb", "keep/fix")
    (world.repo / "a.py").write_text("a = 2\n")
    git(world.repo, "add", "a.py")
    git(world.repo, "update-index", "--cacheinfo", f"160000,{base},sub")
    git(world.repo, "commit", "-qm", "both")
    head = git(world.repo, "rev-parse", "HEAD")
    world.prs[1] = {"state": "OPEN", "baseRefName": "main", "headRefOid": head, "isCrossRepository": False}


@pytest.mark.parametrize("where", ["user", "repo", "variables", "change"])
def test_no_config_hides_a_submodule_change(world, tmp_path, monkeypatch, where):
    submodule_repair(world, "all" if where == "change" else "none")
    if where == "user":
        monkeypatch.setenv("HOME", str(tmp_path))
        (tmp_path / ".gitconfig").write_text("[diff]\n\tignoreSubmodules = all\n")
    elif where == "repo":
        git(world.repo, "config", "diff.ignoreSubmodules", "all")
    elif where == "variables":
        for name, value in (("COUNT", "1"), ("KEY_0", "diff.ignoreSubmodules"), ("VALUE_0", "all")):
            monkeypatch.setenv(f"GIT_CONFIG_{name}", value)
    found = keep_proof.review(world.entry, 1, "task", ask=lambda p: pytest.fail("the reviewer was asked"))
    assert not found["approved"] and "submodule" in found["reason"], found["reason"]


@pytest.mark.parametrize("name, text", [
    (".gitconfig", "[diff]\n\tcontext = 0\n\tnoprefix = true\n\texternal = /usr/bin/true\n[color]\n\tui = always\n"),
    (".config/git/attributes", "*.py -diff\n"),
])
def test_the_diff_for_the_reviewer_does_not_depend_on_the_user(world, tmp_path, monkeypatch, name, text):
    seen = []
    world.repair({"a.py": "one = 1\ntwo = 2\n"}, {"a.py": "one = 1\ntwo = 3\n"})
    keep_proof.review(world.entry, 1, "task", ask=seen.append)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(text)
    keep_proof.review(world.entry, 1, "task", ask=seen.append)
    plain = [re.sub("== .* ==", "", p) for p in seen]
    assert len(plain) == 2 and plain[0] == plain[1] and "\n one = 1\n-two = 2\n+two = 3\n" in plain[0]


@pytest.mark.parametrize("old, new", [("a.py", "a.md"), ("a.md", "a.py")])
@pytest.mark.parametrize("branch", ["keep/fix", "fix/health-deps-2099-01-01"])
def test_both_names_of_a_rename_decide_the_kind(world, branch, old, new):
    world.repair({old: "x = 1\n" * 20}, {new: "x = 1\n" * 20}, branch)
    git(world.repo, "checkout", "-q", branch)
    git(world.repo, "rm", "-q", old)
    git(world.repo, "commit", "-q", "--amend", "-m", "rename")
    git(world.repo, "checkout", "-q", "main")
    git(world.repo, "config", "diff.renames", "copies")
    world.prs = {7: world.row(branch, "2099-01-01T00:00:00Z")}
    assert keep_proof.open_repair(keep_log.start()["token"], "thing", branch, world.repo)["repair"] == "code"


def test_a_link_is_not_shown_to_the_reviewer_and_is_code(world):
    world.repair({"a.md": "a\n"}, {"b.md": "b\n"})
    git(world.repo, "checkout", "-q", "keep/fix")
    (world.repo / "c.md").symlink_to("/etc/hosts")
    head = commit(world.repo, {})
    git(world.repo, "checkout", "-q", "main")
    world.prs = {7: world.row("keep/fix", "2099-01-01T00:00:00Z")}
    found = keep_proof.review(world.entry, 7, "task", ask=lambda p: pytest.fail("the reviewer was asked"))
    assert not found["approved"] and "a link" in found["reason"] and found["head"] == head
    assert keep_proof.open_repair(keep_log.start()["token"], "thing", "keep/fix", world.repo)["repair"] == "code"


def test_a_cut_history_is_refused(world, tmp_path):
    world.repair({"a.py": "a = 1\n"}, {"a.py": "a = 2\n"})
    commit(world.repo, {"later.py": "x = 1\n"})
    subprocess.run(["git", "clone", "-q", "--depth", "1", world.repo.as_uri(), str(tmp_path / "cut")], check=True)
    git(tmp_path / "cut", "remote", "set-url", "origin", URL)
    world.entry["path"] = str(tmp_path / "cut")
    found = keep_proof.review(world.entry, 1, "task", ask=lambda p: pytest.fail("the reviewer was asked"))
    assert not found["approved"] and "shallow" in found["reason"]


def test_every_call_ignores_the_variables_of_the_caller(note, monkeypatch):
    import keep_look
    owner, clone, _ = note
    for name, value in (("GIT_DIR", str(clone / ".git")), ("GH_HOST", "example.com"), ("GH_REPO", "a/b"),
                        ("GH_FORCE_TTY", "1"), ("PYTEST_PLUGINS", "x"), ("KEEP_RUN_TOKEN", "x")):
        monkeypatch.setenv(name, value)
    refs = ["git", "-C", str(owner), "for-each-ref", "--format=%(refname)"]
    assert keep_look._run(refs, 30)[1] == keep_proof._text(refs) == "refs/heads/main\n"
    env = keep_call.env()
    assert env["GH_HOST"] == "github.com" and not {"GIT_DIR", "GH_REPO", "GH_FORCE_TTY", "KEEP_RUN_TOKEN"} & set(env)
    assert not [k for k in keep_call.plain_env() if k.startswith(("GIT_", "PYTEST_"))]


@pytest.mark.parametrize("files, kind", [
    (["uv.lock", "pyproject.toml"], "update"), (["apps/api/requirements.txt"], "update"),
    (["pyproject.toml"], "code"), (["README.md", "docs/a.md"], "document"), (["README.md", "a.py"], "code"),
    (["CMakeLists.txt"], "code"),
    (["uv.lock", "a.py"], "code"), ([".github/workflows/ci.yml"], "code"), ([], "code"),
])
def test_the_kind_comes_from_the_changed_files(files, kind):
    assert keep_proof.kind_of(dict.fromkeys(files, 1)) == kind
    assert keep_proof.kind_of({**dict.fromkeys(files, 1), "docs/link.md": None}) == "code"


def test_commands_refuse_without_a_live_token(monkeypatch, capsys):
    import keep
    monkeypatch.delenv("KEEP_RUN_TOKEN", raising=False)
    assert keep.main(["start"]) == 0
    token = capsys.readouterr().out.split()[2]
    assert keep.main(["start"]) == 1
    assert keep.main(["done", "look"]) == 1
    assert keep.main(["done", "look", "--token", token]) == 0
    assert keep.main(["end", "--token", token, "--possible", "0"]) == 0
    assert keep.main(["done", "look", "--token", token]) == 1
    assert [r["kind"] for r in keep_log.read()] == ["run_start", "part_done", "run_end"]
