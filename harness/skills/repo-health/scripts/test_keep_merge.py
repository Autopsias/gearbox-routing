"""keep_merge.py and keep_rules.py: any false or unknown condition refuses, a refusal and a dry run write nothing,
and no merge starts without its merge_intent.

Real git repos and the real conditions; GitHub, the registries, the two proofs and the merge helper are stand-ins."""
import atexit
import functools
import itertools
import json
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import keep_helper
import keep_log
import keep_merge
import keep_proof
import keep_repos
import keep_rules
from test_keep_proof import commit, git

URL = f"https://github.com/{keep_repos.account()}/thing/pull/1"
NEW_TEST = "from double import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
GATE = '#!/bin/sh\ngit -C "$THING" rev-parse keep/fix\nexit $(cat "$THING/.git/gate")\n'
REPAIR = {"double.py": "def double(x):\n    return x * 2\n", "test_new.py": NEW_TEST,
          "requirements.txt": "thing==1.1\n"}


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


@functools.cache
def template(change):
    """The repo of a World, made once: main with two commits, and the repair on keep/fix."""
    home = Path(tempfile.mkdtemp(prefix="keep-merge-test-")) / "thing"
    atexit.register(shutil.rmtree, home.parent, ignore_errors=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(home)], check=True)
    git(home, "remote", "add", "origin", f"https://github.com/{keep_repos.account()}/thing.git")
    home.joinpath("gate.sh").write_text(GATE)
    home.joinpath("gate.sh").chmod(0o755)
    commit(home, {"double.py": "def double(x):\n    return x\n", "requirements.txt": "thing==1.0\n"})
    tip = commit(home, {"README.md": "thing\n"})
    (home / ".git" / "gate").write_text("0")
    git(home, "checkout", "-qb", "keep/fix")
    head = commit(home, {**REPAIR, **dict(change)})
    git(home, "checkout", "-q", "main")
    return home, tip, head


class World:
    """A repair for which all ten conditions hold. `change` holds more files of the repair."""

    def __init__(self, folder, monkeypatch, change=None):
        self.home, self.patch = folder / "thing", monkeypatch
        made, self.tip, self.head = template(tuple((change or {}).items()))
        shutil.copytree(made, self.home)
        monkeypatch.setenv("THING", str(self.home))
        self.entry = {"name": "thing", "github": f"{keep_repos.account()}/thing", "path": str(self.home), "default_branch": "main",
                      "mode": "merge", "checks_proof": {"workflow": ".github/workflows/ci.yml", "job": "tests"},
                      "one_test": "pytest {test}", "repo_gate": "gate.sh", "owner_paths": ["owned/*"],
                      "docs": ["README.md", ".claude/rules"], "reason": "a test"}
        self.pr = {"state": "open", "draft": False, "merged": False, "merge_commit_sha": None, "title": "Repair double",
                   "created_at": "2026-12-01T00:00:00Z",
                   "commits": 1, "user": {"login": "your-github-user", "type": "User"},
                   "head": {"sha": self.head, "ref": "keep/fix"},
                   "base": {"ref": "main", "repo": {"default_branch": "main"}}}
        self.commits = [self.by_bot(self.head)]
        self.job, self.jobs_count, self.behind, self.ci_count = "success", 1, 0, 1
        self.run, self.on_branch, self.events, self.asked = {}, [(1, None)], [], []
        self.published, self.osv = ago(30), {}
        self.proof, self.reviewed = {"holds": True}, {"approved": True}
        self.writes, self.helper = [], []
        self.token = keep_log.start()["token"]
        keep_log.append("opened", run=self.token[:8], repo="thing", branch="keep/fix", pr=1, head=self.head)
        self.merges = True
        real = keep_proof._run

        def run(argv, timeout=600):
            if argv[0] == "gh":
                return json.dumps(self.gh(argv)).encode()
            if "push" in argv:
                self.writes.append(argv[-2:])
                return b""
            return real([str(self.home) if str(a).startswith("https://github.com") and "fetch" in argv else a
                         for a in argv], timeout)

        monkeypatch.setattr(keep_proof, "_run", run)
        monkeypatch.setattr(keep_merge, "main_list", lambda: {"repos": [self.entry]})
        monkeypatch.setattr(keep_rules, "http", self.http)
        for module in (keep_merge, keep_helper):
            monkeypatch.setattr(module, "_sleep", lambda seconds: None)
        monkeypatch.setattr(keep_merge.kp, "prove", lambda *a: self.answer(self.proof))
        monkeypatch.setattr(keep_merge.kp, "review", lambda *a: self.answer(self.reviewed))
        monkeypatch.setattr(keep_merge, "call_helper", self.call_helper)

    @staticmethod
    def by_bot(sha, author="dependabot[bot]", verified=True, patch="+x", days=9):
        return {"sha": sha, "author": {"login": author}, "committer": {"login": "web-flow"},
                "files": [{"filename": ".github/workflows/ci.yml", "patch": patch}],
                "commit": {"verification": {"verified": verified}, "committer": {"date": ago(days)}}}

    def answer(self, said):
        return {"reason": "said", "head": self.head, "base": self.tip, **said} if said is not None else {}

    def http(self, url, body=None):
        if self.published is None:
            raise OSError("no network")
        return self.osv if body else {"urls": [{"digests": {"sha256": "0"}, "upload_time_iso_8601": self.published}]}

    def gh(self, argv):
        path = argv[2]
        self.asked.append(path)
        if "body=" in argv[-1]:
            self.writes.append(argv[-1])
            return {}
        if argv[1:3] == ["pr", "view"]:
            return {"state": "OPEN", "baseRefName": "main", "headRefOid": self.head, "isCrossRepository": False}
        if "/pulls?" in path:
            return [[{"number": n, "closed_at": closed} for n, closed in self.on_branch]]
        if "/issues/1/events" in path:
            return [[{"event": name} for name in ["labeled", *self.events]]]
        if "/pulls/1/commits" in path:
            return [self.commits]
        if "/pulls/1" in path:
            return self.pr
        return self.gh_runs(path) if "/actions/" in path or "/check-runs" in path else self.gh_commits(path)

    def gh_commits(self, path):
        if path == "graphql":
            return {"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": []}}}}}
        if "/ref/heads/main" in path:
            return {"object": {"sha": self.tip}}
        if "/compare/" in path:
            return {"behind_by": self.behind}
        return next(c for c in self.commits if c["sha"] == path.split("/")[-1])

    def gh_runs(self, path):
        if "/jobs?" in path:
            row = {"name": "tests", "status": "completed", "conclusion": self.job, "steps": []}
            return [{"total_count": self.jobs_count, "jobs": [row]}]
        if "/check-runs" in path:
            return [{"total_count": 1, "check_runs": [{"name": "tests", "status": "completed"}]}]
        if path.endswith("per_page=1"):
            return {"total_count": self.ci_count(path) if callable(self.ci_count) else self.ci_count}
        sha = path.split("head_sha=")[1].split("&")[0]
        push = "event=push" in path
        row = {"id": 5, "path": ".github/workflows/ci.yml", "head_sha": sha, "status": "completed",
               "run_started_at": "2026-12-01T00:00:00Z", "created_at": "2026-12-01T00:00:05Z",
               "head_branch": "main" if push else "keep/fix",
               "head_repository": {"full_name": f"{keep_repos.account()}/thing"},
               "conclusion": "failure" if push else "success", **({} if push else self.run)}
        return [{"total_count": 1, "workflow_runs": [row]}]

    def call_helper(self, case, deadline):
        kinds = [r["kind"] for r in keep_log.read()]
        assert "merge_intent" in kinds, "a merge without a merge_intent"
        self.helper.append(deadline)
        if self.merges:
            self.pr.update(state="closed", merged=True, merge_commit_sha="f" * 40)

    def dependabot(self, *commits):
        """The same pull request, now of Dependabot."""
        self.pr["user"] = {"login": "dependabot[bot]", "type": "Bot"}
        self.commits = [*commits, self.by_bot(self.head)] if commits else self.commits
        self.pr["commits"] = len(self.commits)

    def merge(self, **kw):
        kw.setdefault("test", "test_new.py::test_double")
        return keep_merge.merge(self.token, URL, **kw)

    def rows(self, kind=None):
        return [r for r in keep_log.read() if kind in (None, r["kind"])]


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# --- the matrix: one fault for each condition, false and unknown ---

def old_row(world, **row):
    """A row from before this run, so that condition 9 does not read it."""
    file = keep_log.DIR / "log.ndjson"
    file.write_text(json.dumps({"kind": "opened", "at": "2026", **row}) + "\n" + file.read_text())


def other_head(world):
    file = keep_log.DIR / "log.ndjson"
    file.write_text(file.read_text().replace(world.head, "e" * 40))


def three_merges(world):
    for n in (11, 12, 13):
        keep_log.append("merge_intent", repo="thing", pr=n, head="a", base="b")
        keep_log.append("main_result", repo="thing", pr=n, result="green")


FAULTS = {
    (1, False): lambda w: w.entry.update(mode="pr-only"), (1, None): lambda w: w.pr.pop("draft"),
    (2, False): other_head, (2, None): lambda w: old_row(w, repo="thing"),
    (3, False): {"noxfile.py": "x = 1\n"}, (3, None): {"test_new.py": "def test_x(:\n"},
    (4, False): lambda w: setattr(w, "published", ago(2)), (4, None): lambda w: setattr(w, "published", None),
    (5, False): lambda w: w.reviewed.update(approved=False), (5, None): lambda w: setattr(w, "reviewed", None),
    (6, False): lambda w: setattr(w, "job", "skipped"), (6, None): lambda w: setattr(w, "jobs_count", 9),
    (7, False): lambda w: setattr(w, "behind", 2), (7, None): lambda w: setattr(w, "behind", None),
    (8, False): lambda w: (w.home / ".git" / "gate").write_text("1"),
    (8, None): lambda w: w.entry.update(repo_gate="absent.sh"),
    (9, False): three_merges, (9, None): lambda w: setattr(w, "ci_count", None),
    (10, False): lambda w: (keep_log.DIR / "STOP").touch(), (10, None): lambda w: keep_log.append("stop", why="x"),
}
SINGLES = [(fault,) for fault in FAULTS]
PAIRS = [(a, b) for a, b in itertools.combinations(FAULTS, 2) if a[0] != b[0]]


@pytest.mark.parametrize("faults", SINGLES + PAIRS, ids=str)
def test_each_fault_refuses_and_is_named(tmp_path, monkeypatch, faults):
    extra = [FAULTS[f] for f in faults if isinstance(FAULTS[f], dict)]
    world = World(tmp_path, monkeypatch, extra[0] if extra else None)
    for make in (FAULTS[f] for f in faults):
        if not isinstance(make, dict):
            make(world)
    seen, real = [], keep_merge.judge
    monkeypatch.setattr(keep_merge, "judge", lambda *a: seen.append(real(*a)) or seen[-1])
    before = (keep_log.DIR / "log.ndjson").read_bytes()
    result = world.merge()
    assert {n: ok for n, (ok, _) in seen[0].items() if ok is not True} == dict(faults), seen[0]
    assert not world.helper
    if faults == ((7, False),):
        assert result == "wait"
    else:
        assert result == "refused" and not world.writes
        assert (keep_log.DIR / "log.ndjson").read_bytes() == before


@pytest.mark.parametrize("said", [None, 1, "yes", (1, "one"), ("True", "text"), (True,), {}])
def test_an_answer_that_is_not_exactly_true_refuses(world, monkeypatch, said):
    for number in keep_merge.CONDITIONS:
        monkeypatch.setattr(keep_merge, "CONDITIONS", {n: (lambda case: (True, "")) for n in keep_merge.CONDITIONS})
        keep_merge.CONDITIONS[number] = lambda case: (False, "") if said is None else said
        keep_merge.CONDITIONS[number].__name__ = "fault"
        assert keep_merge.failing(keep_merge.judge(None, keep_merge.CONDITIONS)) == {number}


# --- all ten hold ---

def test_a_dry_run_with_ten_true_conditions_writes_nothing(world):
    before = (keep_log.DIR / "log.ndjson").read_bytes()
    assert world.merge(dry_run=True) == "would merge"
    assert not world.helper and not world.writes
    assert (keep_log.DIR / "log.ndjson").read_bytes() == before


def test_a_dry_run_that_is_behind_writes_nothing(world):
    world.behind = 2
    assert world.merge(dry_run=True) == "refused" and not world.writes and len(world.rows()) == 2


def test_a_merge_has_its_intent_and_its_result(world):
    assert world.merge() == "merged"
    (intent,), (result,) = world.rows("merge_intent"), world.rows("merge_result")
    assert (intent["head"], intent["base"]) == (world.head, world.tip)
    assert intent["failed"] == {".github/workflows/ci.yml": {"conclusion": "failure", "jobs": {}}}
    assert (result["result"], result["merge"]) == ("merged", "f" * 40)
    assert world.helper[0] <= time.time() + keep_merge.HELPER_SECONDS
    assert keep_helper.stops(("thing", 2)) and not keep_helper.stops(("other", 2))


@pytest.mark.parametrize("step", ["wait_for_checks", "judge", "failed_on_main", "call_helper", "result_on_github"])
def test_a_crash_leaves_no_merge_without_an_intent(world, monkeypatch, step):
    def crash(*args):
        if step == "call_helper":
            world.call_helper(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(keep_merge, step, crash)
    with pytest.raises(KeyboardInterrupt):
        world.merge()
    assert len(world.rows("merge_intent")) == (step in ("call_helper", "result_on_github")) == len(world.helper)
    if world.helper:
        assert keep_helper.stops(("thing", 2))


@pytest.mark.parametrize("late", [
    lambda w: setattr(w, "behind", 1), lambda w: setattr(w, "tip", "d" * 40), lambda w: setattr(w, "ci_count", 40),
    lambda w: keep_log.append("stop", repo="other", pr=3), lambda w: (keep_log.DIR / "STOP").touch(),
    lambda w: setattr(w, "entry", {**w.entry, "mode": "pr-only"}),
    lambda w: setattr(w, "entry", {**w.entry, "owner_paths": ["double.py"]}),
    lambda w: setattr(w, "pr", {**w.pr, "title": "Another task"}),
    lambda w: setattr(w, "pr", {**w.pr, "draft": True}), lambda w: setattr(w, "job", "failure"),
    lambda w: w.events.append("base_ref_changed"), lambda w: setattr(w, "published", ago(1))])
def test_what_changes_during_the_long_checks_still_refuses(world, monkeypatch, late):
    real = keep_merge.failed_on_main
    monkeypatch.setattr(keep_merge, "failed_on_main", lambda case: (real(case), late(world))[0])
    assert world.merge() == "refused" and not world.helper and not world.rows("merge_intent")


def test_every_cheap_condition_is_judged_again(world, monkeypatch):
    seen, real = [], keep_merge.judge
    monkeypatch.setattr(keep_merge, "judge", lambda case, numbers: seen.append(set(numbers)) or real(case, numbers))
    assert world.merge() == "merged"
    assert seen == [set(range(1, 11)), set(range(1, 11)) - {5, 8}]


@pytest.mark.parametrize("bot", [False, True])
def test_a_stop_during_the_long_checks_also_holds_the_update_of_a_branch(world, monkeypatch, bot):
    if bot:
        world.dependabot()
    world.behind, real = 1, keep_merge.own_gate
    monkeypatch.setitem(keep_merge.CONDITIONS, 8, lambda c: (real(c), (keep_log.DIR / "STOP").touch())[0])
    keep_merge.CONDITIONS[8].__name__ = "own_gate"
    assert world.merge() == "refused" and not world.writes
    assert not world.rows("update_asked") and len(world.rows("opened")) == 1


# --- conditions 6, 8 and 9: the exact pull request, commit and count ---

@pytest.mark.parametrize("other", [
    lambda w: w.on_branch.append((7, None)), lambda w: w.on_branch.append((7, "2026-12-02T00:00:00Z")),
    lambda w: w.on_branch.clear(), lambda w: w.events.append("base_ref_changed"),
    lambda w: w.run.update(created_at="2026-11-30T00:00:00Z"),
    lambda w: w.run.update(head_branch="keep/other"), lambda w: w.run.update(head_repository={"full_name": "x/thing"})])
def test_a_test_run_of_another_pull_request_does_not_count(world, other):
    other(world)
    assert world.merge() == "refused"


def test_a_pull_request_of_the_branch_that_was_closed_before_is_fine(world):
    world.on_branch.append((7, "2026-11-30T00:00:00Z"))
    assert world.merge() == "merged"


def test_a_second_try_of_an_old_run_is_the_newest():
    runs = [{"id": 9, "run_started_at": "2026-12-01T00:00:00Z"}, {"id": 5, "run_started_at": "2026-12-02T00:00:00Z"}]
    assert max(runs, key=keep_merge._started)["id"] == 5


def test_a_push_run_of_another_branch_is_not_main(world, monkeypatch):
    real = world.gh_runs

    def runs(path):
        pages = real(path)
        if "event=push" in path:
            other = {**pages[0]["workflow_runs"][0], "id": 6, "head_branch": "keep/x", "conclusion": "success"}
            pages = [{"total_count": 2, "workflow_runs": [*pages[0]["workflow_runs"], other]}]
        return pages

    monkeypatch.setattr(world, "gh_runs", runs)
    assert world.merge() == "merged"
    assert world.rows("merge_intent")[0]["failed"][".github/workflows/ci.yml"]["conclusion"] == "failure"


def test_the_gate_must_name_exactly_this_head(world):
    gate = world.home / "gate.sh"
    gate.write_text('#!/bin/sh\necho "a$(git -C "$THING" rev-parse keep/fix)"\n')
    git(world.home, "commit", "-qam", "gate")
    world.tip = git(world.home, "rev-parse", "HEAD").strip()
    assert world.merge() == "refused"


def test_every_ci_run_after_an_update_of_dependabot_counts(world):
    world.dependabot()
    world.pr["head"]["ref"] = "dependabot/pip/a+b"
    world.run["head_branch"] = "dependabot/pip/a+b"
    for head in ("1" * 40, "2" * 40):
        keep_log.append("update_asked", repo="thing", pr=1, head=head, comment="@dependabot rebase")
    first = world.rows("update_asked")[0]["at"].replace(":", "%3A").replace("+", "%2B")
    world.ci_count = lambda path: 39 if f"branch=dependabot%2Fpip%2Fa%2Bb&created=%3E%3D{first}&" in path else 1
    assert world.merge() == "refused"           # 39 on the branch, 1 on the head that the job opened
    assert len([p for p in world.asked if "created=" in p]) == 1      # one question for both requests
    world.ci_count = lambda path: 38 if "created=" in path else 1
    assert world.merge() == "merged"


def test_ci_on_an_accepted_merge_counts_when_the_record_calls_it_open(world):
    keep_log.append("merge_intent", repo="thing", pr=1, head="a", base="b")
    keep_log.append("merge_result", repo="thing", pr=1, head="a", result="open", merge=None)
    world.pr.update(merged=True, merge_commit_sha="f" * 40)
    world.ci_count = lambda path: 40 if "f" * 40 in path else 0
    case = keep_merge.Case(URL, world.token, None, None, world.home)
    assert keep_merge.limits(case)[0] is False


def test_no_merge_without_the_live_token(world):
    keep_log.end(world.token)
    with pytest.raises(keep_log.LockError):
        world.merge()
    assert not world.helper


def test_too_little_time_left_refuses(world, monkeypatch):
    monkeypatch.setattr(keep_merge, "RESERVE", timedelta(hours=6))
    monkeypatch.setattr(keep_merge, "WAIT_FIRST", 0)
    assert world.merge() == "refused"


def test_two_merges_at_once_never_count_the_same_number(world):
    with keep_log.one_merge(), pytest.raises(keep_log.LockError):
        world.merge()
    assert not world.helper
    assert world.merge() == "merged"


def test_a_list_that_can_be_read_once_still_gives_every_condition(world):
    keep_log.append("stop", repo="thing", pr=9)
    assert world.merge(conditions=iter(keep_merge.CONDITIONS)) == "refused"
    assert not world.helper


def test_a_short_list_of_conditions_is_for_a_revert_only(world):
    with pytest.raises(ValueError):
        world.merge(conditions=keep_merge.REVERT)
    with pytest.raises(ValueError):
        world.merge(conditions=(1, 2, 6, 7, 8), revert_of=("thing", 9))
    keep_log.append("main_result", repo="thing", pr=9, result="red_ours")
    keep_log.append("stop", repo="thing", pr=9)
    assert world.merge() == "refused"
    (keep_log.DIR / "STOP").touch()
    assert world.merge(conditions=keep_merge.REVERT, revert_of=("thing", 9)) == "refused"
    (keep_log.DIR / "STOP").unlink()
    assert world.merge(conditions=keep_merge.REVERT, revert_of=("thing", 9)) == "merged"


@pytest.mark.parametrize("rows, open_now", [
    ([("merge_intent", None)], True),
    ([("merge_intent", None), ("merge_result", "not merged")], False),
    ([("merge_intent", None), ("merge_result", "open")], True),
    ([("merge_intent", None), ("merge_result", "merged")], True),
    ([("merge_result", "merged"), ("main_result", "green")], False),
    ([("merge_result", "merged"), ("main_result", "no_run_expected")], False),
    ([("merge_result", "merged"), ("main_result", "red_other")], False),
    ([("merge_result", "merged"), ("main_result", "red_ours")], True),
    ([("merge_result", "merged"), ("main_result", "unknown")], True),
    ([("merge_result", "merged"), ("main_result", "a new word")], True),
    ([("main_result", "unknown"), ("stop_end", None)], False),
    ([("merge_intent", None), ("stop_end", None)], True),
    ([("stop", None)], True), ([("stop", None), ("stop_end", None)], False),
])
def test_which_record_refuses_the_next_merge(rows, open_now):
    for kind, result in rows:
        keep_log.append(kind, repo="thing", pr=3, result=result)
    assert bool(keep_helper.stops(("thing", 4))) == open_now


def test_the_exact_revert_does_not_pass_the_stop_of_another_merge():
    for pr in (3, 4):
        keep_log.append("main_result", repo="thing", pr=pr, result="red_ours")
        keep_log.append("stop", repo="thing", pr=pr)
    (why,) = keep_helper.stops(("thing", 5), ("thing", 3))
    assert "from thing 4" in why


# --- the helper and what GitHub says after it ---

@pytest.mark.parametrize("pr, result", [
    ({"merged": True, "state": "closed", "merge_commit_sha": "f" * 40}, "merged"),
    ({"merged": True, "state": "closed"}, "open"), ({"merged": None, "state": "closed"}, "open"), ({"merged": False, "state": "closed"}, "not merged"),
    ({"merged": False, "state": "open"}, "open"), ({}, "open")])
def test_only_github_says_what_the_result_is(world, monkeypatch, pr, result):
    def helper(case, deadline):
        world.pr = {"merge_commit_sha": None, "head": world.pr["head"], **pr}

    monkeypatch.setattr(keep_merge, "call_helper", helper)
    assert world.merge() == result == world.rows("merge_result")[0]["result"]


def test_the_list_says_when_the_permission_is_gone(world):
    case = keep_merge.Case(URL, world.token, None, None, world.home)
    assert case.still_listed()
    world.entry = {**world.entry, "mode": "pr-only"}
    assert not case.still_listed()


def test_the_list_comes_from_the_repo_of_the_settings_and_not_from_the_environment(monkeypatch):
    asked, listing = [], keep_merge.keep_repos.FILE.read_text(encoding="utf-8")
    for name in ("KEEP_LIST_REPO", "LIST_REPO", "KEEP_ACCOUNT"):
        monkeypatch.setenv(name, "someone/else")

    def text(argv, *_a, **_k):
        asked.append(argv[-1])
        return listing if "/contents/" in argv[-1] else '{"object": {"sha": "abc"}}'

    monkeypatch.setattr(keep_merge.kp, "_text", text)
    assert keep_merge.main_list() == keep_merge.keep_repos.load()
    repo = keep_merge.keep_repos.private()["list_repo"]
    assert asked == [f"repos/{repo}/git/ref/heads/main", f"repos/{repo}/contents/skills/repo-health/keep-repos.json?ref=abc"]


def test_a_repair_cannot_change_how_a_quality_check_of_this_repo_decides():
    entry = next(e for e in keep_merge.keep_repos.load()["repos"] if e["name"] == "your-private-harness")
    assert keep_rules.file_problems({"scripts/quality/_lock_lifecycle_ast.py": ("x = 1\n", "x = 2\n")}, entry, False)


# --- a head that is behind ---

def test_the_branch_of_the_job_gets_main_and_a_row(world):
    world.tip = commit(world.home, {"other.py": "x = 1\n"})
    world.behind = 1
    assert world.merge() == "wait"
    row = world.rows("opened")[-1]
    ((_, ref),) = world.writes
    assert ref == f"{row['head']}:refs/heads/keep/fix" and row["head"] != world.head


def test_a_conflict_with_main_is_no_push(world):
    world.tip = commit(world.home, {"double.py": "def double(x):\n    return 7\n"})
    world.behind = 1
    with pytest.raises(keep_proof.Refused):
        world.merge()
    assert not world.writes and len(world.rows("opened")) == 1


def test_dependabot_is_asked_once(world):
    world.dependabot()
    world.behind = 3
    assert world.merge() == world.merge() == "wait"
    assert world.writes == ["body=@dependabot rebase"] and len(world.rows("update_asked")) == 1


@pytest.mark.parametrize("behind", [0, 3])
def test_a_commit_of_another_person_asks_for_a_new_branch(world, behind):
    world.dependabot(World.by_bot("c" * 40, author="your-github-user"))
    world.behind = behind
    assert world.merge() == "wait" and world.writes == ["body=@dependabot recreate"]


@pytest.mark.parametrize("bad", [{"author": "someone"}, {"verified": False}])
def test_a_commit_that_only_looks_like_dependabot_refuses(world, bad):
    world.dependabot(World.by_bot("c" * 40, **bad))
    world.job = "failure"
    assert world.merge() == "refused" and not world.writes


# --- condition 3 ---

ENTRY = {"owner_paths": ["owned/*"], "repo_gate": "scripts/land.sh", "docs": ["README.md", ".claude/rules"]}
OLD_TEST = "import pytest\n\n\ndef test_old():\n    assert True\n\n\nclass TestOne:\n    def test_a(self):\n        assert 1\n"
ADDED = "\n\ndef test_new(tmp_path):\n    assert tmp_path\n"
SHA = ("a" * 40, "b" * 40)
FLOW = "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@{} # v{}\n      - run: make\n"
IMAGE = "FROM python:{}@sha256:{} AS base\nRUN true\n"


def problems(path, old, new, bot=False):
    return keep_rules.file_problems({path: (old, new)}, ENTRY, bot)


@pytest.mark.parametrize("path, old, new", [
    ("src/app.py", "x = 1\n", "x = 2\n"), ("docs/deploy.md", "a\n", "b\n"), (".claude/rules/a.md", "a\n", "b\n"),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED), ("tests/test_a.py", None, '"""Text."""\nimport os\n' + ADDED),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + "\n    def test_b(self):\n        assert 2\n"),
    ("pyproject.toml", '[project]\ndependencies = ["a==1"]\n', '[project]\ndependencies = ["a==2"]\n')])
def test_a_plain_change_is_allowed(path, old, new):
    assert problems(path, old, new) == []


@pytest.mark.parametrize("path, old, new", [
    *((path, "a\n", "b\n") for path in (
        "tests/conftest.py", "conftest.py", "pytest.ini", "tox.ini", "setup.cfg", ".github/workflows/ci.yml",
        ".github/dependabot.yml", "scripts/check_size.py", "scripts/run_gate.sh", "scripts/land.sh", ".ruff.toml",
        "eslint.config.mjs", ".claude/health/accepted-risks.json", "docs/accepted-risks.md", ".claude/settings.json",
        "app/migrations/0001_a.py", "alembic/env.py", "scripts/deploy.sh", "docker-compose.yml", "infra/main.tf",
        "owned/a.py", "Makefile", "tests/helper.py", "tests/data.json", "web/app.test.ts", "Dockerfile", "a.sql",
        "githooks/pre-commit", "runGate.py")),
    ("tests/test_a.py", OLD_TEST, None),
    ("tests/test_a.py", OLD_TEST, OLD_TEST.replace("assert True", "assert 1") + ADDED),
    ("tests/test_a.py", OLD_TEST, OLD_TEST.replace("    assert True\n", "    assert True  # why\n") + ADDED),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED.replace("test_new", "test_old")),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED + ADDED),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + "\n\n@pytest.mark.slow" + ADDED[1:]),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED + "    pytest.skip('x')\n"),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED + "    getattr(pytest, 'xfail')('x')\n"),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED + "    yield\n"),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + "\n\ndef pytest_runtest_setup():\n    pass\n"),
    ("tests/test_a.py", OLD_TEST, OLD_TEST + ADDED + "\n\npytestmark = 1\n"),
    ("tests/test_a.py", OLD_TEST.replace("TestOne", "TestOne(Base)"),
     OLD_TEST.replace("TestOne", "TestOne(Base)") + "\n    def test_b(self):\n        assert 2\n"),
    ("tests/test_a.py", None, "from conftest import thing\n" + ADDED),
    ("tests/test_a.py", None, "import os\n"),
    ("pyproject.toml", "[tool.ruff]\nselect = ['E']\n", "[tool.ruff]\nselect = []\n"),
    ("package.json", '{"scripts": {"test": "jest"}}', '{"scripts": {"test": "true"}}')])
def test_a_guarded_change_refuses(path, old, new):
    assert problems(path, old, new)


@pytest.mark.parametrize("path, old, new, bot, ok", [
    (".github/workflows/ci.yml", FLOW.format(SHA[0], "7.0.0"), FLOW.format(SHA[1], "7.1.0"), True, True),
    (".github/workflows/ci.yml", FLOW.format(SHA[0], "7.0.0"), FLOW.format(SHA[1], "7.1.0"), False, False),
    (".github/workflows/ci.yml", FLOW.format(SHA[0], "7.0.0"),
     FLOW.format(SHA[1], "7.1.0").replace("make", "true"), True, False),
    (".github/workflows/ci.yml", FLOW.format(SHA[0], "7.0.0"),
     FLOW.format(SHA[1], "7.1.0").replace("actions/checkout", "other/checkout"), True, False),
    ("Dockerfile", IMAGE.format("3.11", "a" * 64), IMAGE.format("3.11", "b" * 64), True, True),
    ("Dockerfile", IMAGE.format("3.11", "a" * 64), "FROM python:3.12 AS base\nRUN true\n", True, False)])
def test_only_dependabot_may_change_a_pinned_version(path, old, new, bot, ok):
    assert (problems(path, old, new, bot) == []) == ok


# --- condition 4, and what is a small update ---

def old_enough(*args):
    return datetime.now(timezone.utc) - timedelta(days=9)


def uv_lock(version, digest="0", source='registry = "https://pypi.org/simple"'):
    return (f'[[package]]\nname = "a"\nversion = "{version}"\nsource = {{ {source} }}\n'
            f'wheels = [{{ url = "https://files.pythonhosted.org/a.whl", hash = "sha256:{digest}" }}]\n')


@pytest.mark.parametrize("path, old, new, ok", [
    ("uv.lock", uv_lock("1.0"), uv_lock("1.1"), True),
    ("uv.lock", uv_lock("1.0"), uv_lock("1.0"), True),
    ("uv.lock", uv_lock("1.0"), uv_lock("1.1", digest="other"), False),
    ("uv.lock", uv_lock("1.0"), uv_lock("1.0", digest="other"), False),
    ("uv.lock", uv_lock("1.0"), uv_lock("1.1", source='git = "https://example.com/a"'), False),
    ("requirements.txt", "a==1\n", "a==2\n", True),
    ("requirements.txt", "a==1\n", "a>=2\n", False),
    ("requirements.txt", "a==1\n", "a==1\n--index-url https://example.com\n", False),
    ("requirements.txt", "a==1\n", "a @ https://example.com/a.whl\n", False),
    ("pyproject.toml", '[project]\ndependencies = ["a>=1"]\n', '[project]\ndependencies = ["a>=2"]\n', False),
    ("package.json", '{"dependencies": {"a": "1.0.0"}}', '{"dependencies": {"a": "1.1.0"}}', False),
    ("Dockerfile", IMAGE.format("3.11", "a" * 64), IMAGE.format("3.11", "b" * 64), True)])
def test_each_new_version_is_checked(world, path, old, new, ok):
    assert (keep_rules.version_problems({path: (old, new)}, old_enough) == []) == ok


def test_a_range_is_fine_when_the_lock_file_names_the_version(world):
    files = {"pyproject.toml": ('[project]\ndependencies = ["a>=1"]\n', '[project]\ndependencies = ["a>=1.1"]\n'),
             "uv.lock": (uv_lock("1.0"), uv_lock("1.1"))}
    assert keep_rules.version_problems(files, old_enough) == []


LOCK_B = uv_lock("1.0").replace('"a"', '"b"')


@pytest.mark.parametrize("wanted, lock, ok", [
    ("a>=1.1", uv_lock("1.1"), True), ("a[x]>=1,<2 ; python_version > '3'", uv_lock("1.1"), True),
    ("a~=1.1", uv_lock("1.9"), True), ("a", uv_lock("1.1"), True), ("A>=1.1", uv_lock("1.1"), True),
    ("b>=2", uv_lock("1.1"), False), ("b>=2", uv_lock("1.1") + LOCK_B, False), ("a>=2", uv_lock("1.1"), False),
    ("a>=1,<1.1", uv_lock("1.1"), False), ("a!=1.1", uv_lock("1.1"), False), ("a~=1.1", uv_lock("2.0"), False),
    ("aa>=1", uv_lock("1.1"), False), ("a==1.*", uv_lock("1.1"), False), ("a>=1", uv_lock("1.1rc1"), False),
    ("a>=1", uv_lock("1.1") + uv_lock("0.9"), False), ("a @ https://example.com/a.whl", uv_lock("1.1"), False),
    ("a>=1", uv_lock("1.1", source='git = "https://example.com/a"'), False), ("a>=1", None, False)])
def test_a_changed_lock_file_excuses_only_what_it_resolves(wanted, lock, ok):
    files = {"pyproject.toml": ("[project]\n", f'[project]\ndependencies = ["{wanted}"]\n'), "uv.lock": (uv_lock("1.0"), lock)}
    found = [key for key, *_ in keep_rules.new_versions(files) if key[0] == "other" and key[1] == wanted]
    assert (found == []) == ok


def npm_lock(**places):
    rows = {f"node_modules/{place.replace('__', '/node_modules/')}": {
        "version": version, "resolved": "https://registry.npmjs.org/x.tgz", "integrity": f"sha512-{version}"}
        for place, version in places.items()}
    return json.dumps({"packages": {"": {"name": "app"}, **rows}})


@pytest.mark.parametrize("wanted, places, ok", [
    ("^1.1.0", {"a": "1.2.0"}, True), ("~1.1.0", {"a": "1.1.5"}, True), ("1.1.0", {"a": "1.1.0"}, True),
    ("^1.1.0", {"a": "1.2.0", "b__a": "0.5.0"}, True), ("^0.2.0", {"a": "0.2.9"}, True),
    ("^0.2.0", {"a": "0.3.0"}, False), ("~1.1.0", {"a": "1.2.0"}, False), ("1.1.0", {"a": "1.1.1"}, False),
    ("^2.0.0", {"a": "1.2.0", "b__a": "2.0.0"}, False), ("^2.0.0", {"b": "2.0.0"}, False),
    ("*", {"a": "1.2.0"}, False)])
def test_the_npm_lock_file_excuses_only_the_version_at_the_top(wanted, places, ok):
    files = {"package.json": ("{}", json.dumps({"dependencies": {"a": wanted}})),
             "package-lock.json": (npm_lock(a="1.0.0"), npm_lock(**places))}
    assert (("other", "a", wanted) not in [key for key, *_ in keep_rules.new_versions(files)]) == ok


@pytest.mark.parametrize("path, patch, ok", [
    (".github/workflows/ci.yml", "+      - uses: actions/checkout@{} # v7.1.0", True),
    ("Dockerfile", "+FROM python:3.11@sha256:{}", False),
    (".github/workflows/ci.yml", "+      - uses: other-actions/checkout@{} # v7.1.0", False),
    (".github/workflows/ci.yml", "+      - uses: actions/checkout-more@{} # v7.1.0", False),
    (".github/workflows/ci.yml", "+      - uses: actions/checkout@{}ff # v7.1.0", False),
    (".github/workflows/ci.yml", "+      # actions/checkout@{}", False),
    (".github/workflows/ci.yml", "-      - uses: actions/checkout@{} # v7.1.0", False),
    ("README.md", "+      - uses: actions/checkout@{} # v7.1.0", False)])
def test_only_a_line_with_this_exact_pin_gives_a_date(path, patch, ok):
    assert keep_rules.adds_pin(path, patch.format(SHA[1]), "actions/checkout", SHA[1]) == ok


@pytest.mark.parametrize("version", ["v2", "v7.1.0", "main", SHA[1][:12]])
def test_a_name_that_can_move_gives_an_action_no_age(version):
    files = {".github/workflows/a.yml": (FLOW.format(SHA[0], "1.0.0"), FLOW.format(version, "7.1.0"))}
    old = lambda *_: datetime(2020, 1, 1, tzinfo=timezone.utc)  # noqa: E731
    assert "can move" in " ".join(keep_rules.version_problems(files, old))


def test_young_versions_and_malware_refuse(world):
    files = {"uv.lock": (uv_lock("1.0"), uv_lock("1.1"))}
    world.osv = {"vulns": [{"id": "GHSA-1"}]}
    assert keep_rules.version_problems(files, old_enough) == []
    world.osv = {"vulns": [{"id": "MAL-2026-1"}]}
    assert "malware" in keep_rules.version_problems(files, old_enough)[0]
    world.osv, world.published = {}, ago(2.9)
    assert "less than 3 days" in keep_rules.version_problems(files, old_enough)[0]


def test_the_age_of_an_action_is_the_first_commit_of_dependabot(world, tmp_path):
    named = f"+      - uses: actions/checkout@{SHA[1]} # v7.1.0"
    world.commits = [World.by_bot("c" * 40, patch=named, days=8, author="someone"),
                     World.by_bot("d" * 40, patch=named, days=5), World.by_bot(world.head, patch=named, days=1)]
    world.pr["commits"] = 3
    world.commits.insert(0, World.by_bot("b" * 40, patch=named.replace("checkout@", "checkout-more@"), days=9))
    world.pr["commits"] = 4
    case = keep_merge.Case(URL, None, None, None, tmp_path)
    assert (datetime.now(timezone.utc) - case.first_named("actions/checkout", SHA[1])).days == 5
    with pytest.raises(keep_proof.Refused):
        case.first_named("actions/checkout", SHA[0])


@pytest.mark.parametrize("path, old, new, small", [
    ("uv.lock", uv_lock("1.0"), uv_lock("1.1"), True), ("uv.lock", uv_lock("1.9"), uv_lock("2.0"), False),
    ("uv.lock", uv_lock("1.1"), uv_lock("1.0"), False), ("uv.lock", uv_lock("0.1.1"), uv_lock("0.1.2"), True),
    ("uv.lock", uv_lock("0.1"), uv_lock("0.2"), False), ("uv.lock", uv_lock("1.0"), uv_lock("1.1rc1"), False),
    ("uv.lock", uv_lock("1.0"), uv_lock("1.0") + uv_lock("1.0").replace('"a"', '"new"'), False),
    ("uv.lock", uv_lock("1.0") + uv_lock("2.0"), uv_lock("2.0") + uv_lock("2.1"), False),
    ("uv.lock", uv_lock("1.0") + uv_lock("2.0"), uv_lock("1.0") + uv_lock("2.1"), True),
    ("uv.lock", uv_lock("1.0") + uv_lock("2.0") + LOCK_B, uv_lock("2.0") + LOCK_B.replace("1.0", "1.1"), False),
    ("package-lock.json", npm_lock(a="1.0.0", b__a="2.0.0"), npm_lock(a="1.1.0", b__a="2.0.0"), True),
    ("package-lock.json", npm_lock(a="1.0.0", b__a="2.0.0", c="1.0.0"),
     npm_lock(a="2.0.0", b__a="2.0.0", c="1.1.0"), False),
    (".github/workflows/a.yml", FLOW.format(SHA[0], "7.0.0"), FLOW.format(SHA[1], "7.0.0"), False),
    (".github/workflows/a.yml", FLOW.format(SHA[0], "7.0.0"), FLOW.format(SHA[1], "7.1.0"), True),
    ("Dockerfile", IMAGE.format("latest", "a" * 64), IMAGE.format("latest", "b" * 64), False),
    (".github/workflows/a.yml", FLOW.format(SHA[0], "7.0.0"), FLOW.format(SHA[1], "8.0.0"), False),
    ("Dockerfile", IMAGE.format("3.11", "a" * 64), IMAGE.format("3.11", "b" * 64), True),
    ("Dockerfile", IMAGE.format("3.11", "a" * 64), IMAGE.format("3.12", "b" * 64), False)])
def test_what_is_a_small_update(path, old, new, small):
    assert keep_rules.is_small_update({path: (old, new)}) == small


@pytest.mark.parametrize("hidden", ["# note \\\nevil==1\n", "  # note \\\r\nevil==1\n", *(
    f"# note{mark}evil==1\n" for mark in "\r\v\f\x1c\x85\u2028")])
def test_a_package_that_only_pip_sees_refuses(hidden):
    with pytest.raises(keep_rules.Refused):
        keep_rules.new_versions({"requirements.txt": ("a==1\n", "a==1\n" + hidden)})


def test_an_ordinary_comment_and_a_long_line_are_read():
    text = "# note\r\na==2 \\\n    --hash=sha256:" + "0" * 64 + "  # why\n"
    assert keep_rules.new_versions({"requirements.txt": ("a==1\n", text)}) == [(("PyPI", "a", "2"), {"sha256:" + "0" * 64})]


def test_a_large_step_between_versions_that_both_stay_is_seen():
    three, four = FLOW.format(SHA[0], "3.0.0"), FLOW.format(SHA[1], "4.0.0")
    small = [FLOW.replace("checkout", "setup-python").format(sha * 40, f"5.{n}.0") for n, sha in enumerate("cd")]
    path = ".github/workflows/a.yml"
    assert keep_rules.is_small_update({path: (three + three + four + small[0], three + three + four + small[1])})
    assert not keep_rules.is_small_update({path: (three + three + four + small[0], three + four + four + small[1])})


@pytest.mark.parametrize("change, title, wanted", [
    ({}, "code", ["prove", "review"]), ({"only": {"README.md": "new\n"}}, "document", ["review"])])
def test_which_proof_is_asked_for(world, monkeypatch, change, title, wanted):
    asked = []
    monkeypatch.setattr(keep_merge.kp, "prove", lambda *a: asked.append("prove") or world.answer({"holds": True}))
    monkeypatch.setattr(keep_merge.kp, "review", lambda *a: asked.append("review") or world.answer({"approved": True}))
    if change:
        git(world.home, "checkout", "-q", "-B", "keep/fix", "main")
        world.head = world.pr["head"]["sha"] = commit(world.home, change["only"])
        keep_log.append("opened", repo="thing", pr=1, head=world.head)
    assert world.merge(dry_run=True, test=None if change else "t.py::t") == "would merge"
    assert asked == wanted


def test_a_proof_of_another_commit_does_not_count(world):
    world.reviewed["head"] = "e" * 40
    assert world.merge() == "refused"


def test_a_repair_in_code_without_a_test_refuses(world):
    assert world.merge(test=None) == "refused"
