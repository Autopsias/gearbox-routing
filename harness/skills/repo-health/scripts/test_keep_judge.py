"""keep_judge.py: each way a push workflow can end after a merge gives its one result, and a doubt is never green.

Hub plays GitHub on a bare git repo on disk, with a clock of its own; its answers have the form of real ones."""
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

import keep_after
import keep_failures
import keep_judge
import keep_log
import keep_merge
import keep_proof
import keep_repos
import keep_revert
from test_keep_proof import commit, git

URL = f"https://github.com/{keep_repos.account()}/thing.git"
CI, SEC = ".github/workflows/ci.yml", ".github/workflows/security.yml"
FILES = {CI: "on:\n  push:\n    branches: [main]\n    paths-ignore: ['notes/**']\n  pull_request:\n",
         SEC: "on:\n  push:\n    branches: [main]\n    paths: ['*.py']\n",
         ".github/workflows/nightly.yml": "on:\n  schedule:\n    - cron: '0 2 * * *'\n",
         "double.py": "def double(x):\n    return x * 2\n\n\ndef half(x):\n    return x / 2\n", "notes/a.md": "a\n"}
STEPS = {"tests": ["Set up", "Run tests"], "lint": ["Set up", "Audit"]}
OK, STOPPED, NEVER = "success", "cancelled", "never"
TEST_A = {("tests", "Run tests"): ["test_a.py::test_x[1 - 2]"]}
TEST_B = {("tests", "Run tests"): ["test_b.py::test_y"]}
BOTH = {("tests", "Run tests"): ["test_a.py::test_x[1 - 2]", "test_b.py::test_y"]}
AUDIT = {("lint", "Audit"): []}


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


class Hub:
    """main with FILES, pull requests, and runs whose ends are given for each attempt."""

    def __init__(self, folder, monkeypatch):
        self.home, self.bare, self.later = folder / "thing", folder / "hub.git", 0
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.home)], check=True)
        git(self.home, "remote", "add", "origin", URL)
        self.first = commit(self.home, FILES)
        subprocess.run(["git", "clone", "-q", "--bare", str(self.home), str(self.bare)], check=True)
        self.entry = {"name": "thing", "github": f"{keep_repos.account()}/thing", "path": str(self.home), "default_branch": "main",
                      "mode": "merge", "checks_proof": {"workflow": CI, "job": "tests"}, "one_test": "pytest {test}",
                      "repo_gate": None, "owner_paths": [], "docs": [], "reason": "a test", "repeat": [CI, SEC]}
        self.pulls, self.runs, self.posts, self.broken = {}, [], [], lambda path: False
        self.rights = "read"
        self.on_main = {}           # {number of the pull request: {workflow: ends of its attempts on main}}
        real = keep_proof._run

        def run(argv, timeout=600):
            if argv[0] == "gh":
                said = self.gh(argv)
                return said if isinstance(said, bytes) else json.dumps(said).encode()
            if {"fetch", "ls-remote", "push"} & set(argv):
                argv = [str(self.bare) if a == URL or a == "origin" and "push" in argv else a for a in argv]
            return real(argv, timeout)

        monkeypatch.setattr(keep_proof, "_run", run)
        monkeypatch.setattr(keep_proof, "find_entry", lambda repo: self.entry)
        monkeypatch.setattr(keep_repos, "load", lambda: {"repos": [self.entry]})
        monkeypatch.setattr(keep_merge, "main_list", lambda: {"repos": [self.entry]})
        monkeypatch.setattr(keep_merge, "call_helper", lambda case, deadline: self.merge(case.number))
        for module in (keep_judge, keep_after):
            monkeypatch.setattr(module, "_now", self.now)
            monkeypatch.setattr(module, "_sleep", self.sleep)
        monkeypatch.setattr(keep_revert, "_sleep", self.sleep)

    def now(self):
        return time.time() + self.later

    def sleep(self, seconds):
        self.later += seconds

    def tip(self):
        return git(self.bare, "rev-parse", "main")

    def start(self, path, sha, ends, event="push", branch="main", after=0):
        self.runs.append({"id": len(self.runs) + 1, "path": path, "head_sha": sha, "event": event, "ends": list(ends),
                          "head_branch": branch, "attempt": 1, "started": self.now() + after, "minutes": 10, "starts": [self.now() + after]})
        return self.runs[-1]

    def open(self, branch, files, number=None):
        """A pull request from main with this change."""
        git(self.home, "fetch", "-q", str(self.bare), "+main:refs/heads/" + branch)
        git(self.home, "checkout", "-q", branch)
        for name in [name for name, text in files.items() if text is None]:
            (self.home / name).unlink()
        head = commit(self.home, {name: text for name, text in files.items() if text is not None})
        git(self.home, "push", "-q", str(self.bare), branch)
        git(self.home, "checkout", "-q", "main")
        return self.add_pull(branch, head, number or len(self.pulls) + 1)

    def add_pull(self, branch, head, number):
        self.pulls[number] = {
            "number": number, "state": "open", "draft": False, "merged": False, "merge_commit_sha": None,
            "title": "a change", "created_at": stamp(self.now() - 60), "closed_at": None, "merged_at": None,
            "user": {"login": "your-github-user", "type": "User"}, "updated_at": stamp(self.now()),
            "head": {"sha": head, "ref": branch, "repo": {"full_name": f"{keep_repos.account()}/thing"}},
            "base": {"ref": "main", "repo": {"default_branch": "main"}}}
        self.start(CI, head, [OK], "pull_request", branch)["minutes"] = 0
        return number

    def merge(self, number):
        """What the merge helper does: one commit on main, whose runs start at once."""
        pull, tip = self.pulls[number], self.tip()
        tree = git(self.bare, "merge-tree", "--write-tree", tip, pull["head"]["sha"])
        made = git(self.bare, "commit-tree", tree, "-p", tip, "-m", f"pull {number}")
        git(self.bare, "update-ref", "refs/heads/main", made)
        pull.update(state="closed", merged=True, merge_commit_sha=made, merged_at=stamp(self.now()),
                    closed_at=stamp(self.now()), updated_at=stamp(self.now()))
        for path, ends in self.on_main.get(number, {CI: [OK], SEC: [OK]}).items():
            self.start(path, made, ends)
        return made

    # --- the answers ---

    def row(self, run):
        end = run["ends"][min(run["attempt"], len(run["ends"])) - 1]
        done = end != NEVER and self.now() >= run["started"] + run["minutes"] * 60
        word = None if not done else "failure" if isinstance(end, dict) else end
        return {"id": run["id"], "path": run["path"], "head_sha": run["head_sha"], "event": run["event"],
                "head_branch": run["head_branch"], "run_attempt": run["attempt"], "workflow_id": run["path"],
                "status": "completed" if done else "in_progress", "conclusion": word,
                "created_at": stamp(run["started"]), "run_started_at": stamp(run["started"]),
                "head_repository": {"full_name": f"{keep_repos.account()}/thing"}}

    def jobs(self, run):
        end, rows = run["ends"][min(run["attempt"], len(run["ends"])) - 1], []
        for number, (job, steps) in enumerate(STEPS.items()):
            red = [step for step in steps if isinstance(end, dict) and (job, step) in end]
            cut = isinstance(end, dict) and end.get("cut") == job
            rows.append({"id": run["id"] * 10 + number, "name": job, "conclusion": "failure" if red else STOPPED if cut
                         else OK, "steps": [{"name": s, "number": n, "conclusion": "failure" if s in red else None if cut
                                             else OK} for n, s in enumerate(steps)]})
        return rows

    def log(self, job):
        run = self.runs[job // 10 - 1]
        end = run["ends"][min(run["attempt"], len(run["ends"])) - 1]
        job, counts = list(STEPS)[job % 10], []
        names = [n for at, found in (end.items() if isinstance(end, dict) else ()) if at[0] == job for n in found]
        if names or job == "tests" and (job, "Run tests") not in (end if isinstance(end, dict) else ()):
            counts = [f"{len(names)} failed, 4 passed in 2.01s" if names else "4 passed in 2.01s"]
        lines = [f"\x1b[31mFAILED\x1b[0m {n} - AssertionError: no" for n in names if n != "unread"]
        return "\n".join("2026-12-28T01:00:00.1234567Z " + line for line in
                         [*lines, *run.get("said", []), *counts]).encode()

    def gh(self, argv):
        if argv[1] == "pr":
            return self.gh_pr(argv)
        words = [a for a in argv[2:] if a == "user" or a.startswith("repos/")]
        url = urlsplit(words[0])
        path, asked = url.path.removeprefix(f"repos/{keep_repos.account()}/thing/"), {k: v[0] for k, v in parse_qs(url.query).items()}
        if self.broken(words[0]):
            raise keep_proof.Refused("HTTP 502")
        if "POST" in argv:
            self.posts.append(path)
            run = self.runs[int(path.split("/")[2]) - 1]
            assert self.row(run)["status"] == "completed", "a second try of a run that still works"
            run.update(attempt=run["attempt"] + 1, started=self.now())
            run["starts"].append(self.now())
            return b""
        said = self.answer(path, asked)
        return [said] if "--slurp" in argv else said

    def answer(self, path, asked):
        if path == "user":
            return {"login": "your-github-user", "id": 5}
        if path == "pulls":
            return self.pull_list(asked)
        if found := re.fullmatch(r"pulls/(\d+)", path):
            return self.pulls[int(found[1])]
        if path.startswith("compare/"):
            return {"behind_by": int(git(self.bare, "rev-list", "--count", path[8:].replace("...", "..").split("..")[0],
                                         "^" + path.split("...")[1]))}
        if path == "actions/permissions/workflow":
            return {"default_workflow_permissions": self.rights}
        if path.startswith("git/ref/"):
            return {"object": {"sha": self.tip()}}
        if path.startswith("git/commits/"):
            return {"parents": [{"sha": git(self.bare, "rev-parse", path[12:] + "^1")}]}
        if path.endswith("/events"):
            return []
        if path.endswith("/check-runs"):
            return {"total_count": 1, "check_runs": [{"name": "tests", "status": "completed"}]}
        return self.answer_runs(path, asked)

    def pull_list(self, asked):
        rows = [p for p in self.pulls.values() if "head" not in asked or asked["head"] == keep_repos.account() + ":" + p["head"]["ref"]]
        return [p for p in rows if asked["state"] == "all" or p["state"] == "closed"]

    def answer_runs(self, path, asked):
        if found := re.fullmatch(r"actions/runs/(\d+)/jobs", path):
            rows = self.jobs(self.runs[int(found[1]) - 1])
            return {"total_count": len(rows), "jobs": rows}
        if found := re.fullmatch(r"actions/runs/(\d+)/attempts/(\d+)", path):
            run = self.runs[int(found[1]) - 1]
            return self.row({**run, "attempt": int(found[2]), "minutes": 0,
                             "started": run["starts"][int(found[2]) - 1]})
        if found := re.fullmatch(r"actions/jobs/(\d+)/logs", path):
            return self.log(int(found[1]))
        rows = [r for r in map(self.row, (r for r in self.runs if r["started"] <= self.now()))
                if all(asked.get(k) in (None, r[v]) for k, v in
                       (("head_sha", "head_sha"), ("event", "event"), ("branch", "head_branch")))
                and path in ("actions/runs", f"actions/workflows/{r['path']}/runs")]
        return {"total_count": len(rows), "workflow_runs": rows}

    def gh_pr(self, argv):
        if argv[2] == "create":
            branch = argv[argv.index("--head") + 1]
            self.add_pull(branch, git(self.bare, "rev-parse", branch), len(self.pulls) + 1)
            return b""
        if argv[2] == "view":
            pull = self.pulls[int(argv[3])]
            return {"state": "MERGED" if pull["merged"] else pull["state"].upper(), "baseRefName": "main",
                    "headRefOid": pull["head"]["sha"], "mergeCommit": {"oid": pull["merge_commit_sha"]},
                    "isCrossRepository": False}
        branch = argv[argv.index("--head") + 1]
        return [{"number": p["number"], "headRefOid": p["head"]["sha"], "createdAt": p["created_at"],
                 "isCrossRepository": False, "baseRefName": "main"}
                for p in self.pulls.values() if p["head"]["ref"] == branch and p["state"] == "open"]


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")


@pytest.fixture
def hub(tmp_path, monkeypatch):
    return Hub(tmp_path, monkeypatch)


def judged(hub, tmp_path, on_main, before=None, failed=None, files=None):
    """The result of one merge whose workflows end like this."""
    for path, ends in (before or {}).items():
        hub.start(path, hub.first, ends, after=-3600)
    number = hub.open("keep/fix", files or {"double.py": "def double(x):\n    return x\n"})
    hub.on_main[number] = on_main
    made = hub.merge(number)
    merge = keep_judge.Merge(hub.entry, made, hub.pulls[number]["merged_at"], failed, tmp_path)
    found = keep_judge.judge(merge, hub.now() + 5 * 3600)
    return keep_judge.one_result(found), found


BEFORE = {CI: [OK], SEC: [OK]}
CASES = {
    "both green": ({CI: [OK], SEC: [OK]}, BEFORE, "green"),
    "red, then green on the second try": ({CI: [TEST_A, OK], SEC: [OK]}, BEFORE, "green"),
    "cancelled, then green": ({CI: [STOPPED, OK], SEC: [OK]}, BEFORE, "green"),
    "cancelled, red, then green": ({CI: [STOPPED, TEST_A, OK], SEC: [OK]}, BEFORE, "green"),
    "cancelled twice": ({CI: [STOPPED, STOPPED], SEC: [OK]}, BEFORE, "unknown"),
    "no run": ({SEC: [OK]}, BEFORE, "unknown"),
    "no end": ({CI: [NEVER], SEC: [OK]}, BEFORE, "unknown"),
    "no end of the second try": ({CI: [TEST_A, NEVER], SEC: [OK]}, BEFORE, "unknown"),
    "skipped": ({CI: ["skipped"], SEC: [OK]}, BEFORE, "unknown"),
    "red only since the merge": ({CI: [TEST_A], SEC: [OK]}, BEFORE, "red_ours"),
    "a job without tests, red only since the merge": ({CI: [AUDIT], SEC: [OK]}, BEFORE, "red_ours"),
    "red before too, seen on its second try": ({CI: [TEST_A], SEC: [OK]}, {CI: [OK, TEST_A], SEC: [OK]}, "red_other"),
    "red before already": ({CI: [AUDIT], SEC: [OK]}, {CI: [AUDIT], SEC: [OK]}, "red_other"),
    "one more test than before": ({CI: [BOTH], SEC: [OK]}, {CI: [TEST_A], SEC: [OK]}, "red_ours"),
    "another test than before": ({CI: [TEST_B], SEC: [OK]}, {CI: [TEST_A], SEC: [OK]}, "red_ours"),
    "one test less than before": ({CI: [TEST_A], SEC: [OK]}, {CI: [BOTH], SEC: [OK]}, "red_other"),
    "the same short name twice": (
        {CI: [{("tests", "Run tests"): ["test_a.py::test_x[1 - 2]", "test_a.py::test_x[1 - 3]"]}], SEC: [OK]},
        {CI: [TEST_A], SEC: [OK]}, "red_ours"),
    "names not read after": ({CI: [{("tests", "Run tests"): ["unread"]}], SEC: [OK]}, BEFORE, "unknown"),
    "names not read before": ({CI: [TEST_A], SEC: [OK]}, {CI: [{("tests", "Run tests"): ["unread"]}], SEC: [OK]},
                              "unknown"),
    "no count of tests": ({CI: [{("tests", "Run tests"): []}], SEC: [OK]}, BEFORE, "unknown"),
    "no run before": ({CI: [TEST_A], SEC: [OK]}, {SEC: [OK]}, "unknown"),
    "before cancelled by the merge, then green": ({CI: [TEST_A], SEC: [OK]}, {CI: [STOPPED, OK]}, "red_ours"),
    "before cancelled three times": ({CI: [TEST_A], SEC: [OK]}, {CI: [STOPPED]}, "unknown"),
    "before has no end": ({CI: [TEST_A], SEC: [OK]}, {CI: [OK, NEVER]}, "unknown"),
    "before the job did not run": ({CI: [AUDIT], SEC: [OK]}, {CI: [{**TEST_A, "cut": "lint"}]}, "unknown"),
    "red as before, but a job was cut off": ({CI: [{**TEST_A, "cut": "lint"}], SEC: [OK]}, {CI: [TEST_A]}, "unknown"),
    "ours and unknown": ({CI: [TEST_A], SEC: [STOPPED]}, BEFORE, "red_ours"),
    "unknown and from outside": ({CI: [STOPPED], SEC: [AUDIT]}, {CI: [OK], SEC: [AUDIT]}, "unknown"),
    "from outside and green": ({CI: [OK], SEC: [AUDIT]}, {CI: [OK], SEC: [AUDIT]}, "red_other"),
    "ours and from outside": ({CI: [TEST_A], SEC: [AUDIT]}, {CI: [OK], SEC: [AUDIT]}, "red_ours"),
}


@pytest.mark.parametrize("case", CASES)
def test_each_case_has_its_one_result(hub, tmp_path, case):
    on_main, before, wanted = CASES[case]
    result, found = judged(hub, tmp_path, on_main, before)
    assert result == wanted, found
    assert len(hub.posts) == len(set(hub.posts)) or "cancelled" in case, "more than one second try of one kind"


@pytest.mark.parametrize("failed,result", [({"lint": ["Audit"]}, "red_other"), ({"lint": ["Set up"]}, "red_ours")])
def test_a_failure_that_merge_intent_names_was_there_before(hub, tmp_path, failed, result):
    intent = {CI: {"conclusion": "failure", "jobs": failed}}
    assert judged(hub, tmp_path, {CI: [AUDIT], SEC: [OK]}, BEFORE, intent)[0] == result


def test_merge_intent_has_no_names_of_tests_so_it_excuses_none(hub, tmp_path):
    intent = {CI: {"conclusion": "failure", "jobs": {"tests": ["Run tests"]}}}
    assert judged(hub, tmp_path, {CI: [TEST_A], SEC: [OK]}, BEFORE, intent)[0] == "red_ours"


def test_a_late_run_still_counts(hub, tmp_path, monkeypatch):
    real = hub.start
    monkeypatch.setattr(hub, "start", lambda *a, **k: real(*a, **{"after": 25 * 60, **k}))
    assert judged(hub, tmp_path, {CI: [OK], SEC: [OK]}, BEFORE)[0] == "green"
    assert hub.later > 25 * 60


@pytest.mark.parametrize("files,left", [({"notes/a.md": "b\n"}, []), ({"notes/a.md": None}, []),
                                        ({"other.md": "b\n"}, [CI]), ({"notes/b.py": "b\n"}, [])])
def test_filters_say_which_workflow_is_expected(hub, tmp_path, files, left):
    result, found = judged(hub, tmp_path, {path: [OK] for path in left}, BEFORE, files=files)
    assert (result, list(found)) == ("green" if left else "no_run_expected", left)


@pytest.mark.parametrize("times,result", [(2, "green"), (10**6, "unknown")])
@pytest.mark.parametrize("what", ["event=push", "/attempts/", "/jobs?", "/logs"])
def test_a_read_error_is_tried_again_and_then_unknown(hub, tmp_path, what, times, result):
    seen = []
    hub.broken = lambda path: what in path and (seen.append(path) or len(seen) <= times)
    ours = [OK] if what == "event=push" else [TEST_A]
    said = judged(hub, tmp_path, {CI: ours, SEC: [OK]}, BEFORE)[0]
    assert said == (result if what == "event=push" or result == "unknown" else "red_ours") and len(seen) > 2


def test_a_second_try_waits_until_no_other_run_works_on_main(hub, tmp_path):
    other = hub.start(CI, "c" * 40, [OK], after=0)
    other["minutes"] = 45
    assert judged(hub, tmp_path, {CI: [STOPPED, OK], SEC: [OK]}, BEFORE)[0] == "green"
    assert hub.runs[-2]["started"] >= other["started"] + 45 * 60 and hub.runs[-2]["attempt"] == 2


READS = "permissions:\n  contents: read\n"
JOB = READS + "jobs:\n  a:\n    "


@pytest.mark.parametrize("text,why", [
    (READS, ""), ("permissions: read-all\n", ""), ("permissions: {}\n", ""), ("jobs: {}\n", None),
    ("permissions:\n  issues: write\n", ""), (READS + "# ${{ secrets.AWS_KEY }}\n", ""),
    (JOB + "env: {A: '${{ secrets.GITHUB_TOKEN || secrets.test_key }}'}\n", ""),
    (JOB + "if: ${{ needs.secrets-scan.result == needs.secrets.result }}\n", ""),
    ("permissions: write-all\n", "token"), ("permissions:\n  contents: write\n", "token"),
    (JOB + "permissions: {id-token: write}\n", "token"), (JOB + "environment: production\n", "environment"),
    (JOB + "uses: ./.github/workflows/deploy.yml\n", "another workflow"),
    (JOB + "env: {A: '${{ secrets.TEST_KEY }} ${{ secrets.AWS_KEY }}'}\n", "AWS_KEY"),
    (JOB + "steps:\n    - run: echo ${{ secrets['AWS_KEY'] }}\n", "computed name"),
    (JOB + "steps:\n    - run: echo ${{ toJSON(secrets) }}\n", "computed name"),
    (JOB + """name: "${{ format('{{0}} }}', secrets.AWS_KEY) }}"\n""", "AWS_KEY"),
    (JOB + "name: ${{ 'open }}\n", "no clear end"),
    ("a: [\n", "cannot be read"), ("", "cannot be read")])
def test_a_workflow_that_could_deploy_is_known_by_its_file(text, why):
    said = keep_judge.may_publish(text and "on: push\n" + text, ["TEST_KEY"])
    assert said == why if not why else why in said


DEPLOYS = FILES[CI] + "permissions:\n  contents: write\n"
BREAKS = {"double.py": "def double(x):\n    return x\n"}


@pytest.mark.parametrize("ends", [[TEST_A, OK], [STOPPED, OK]])
@pytest.mark.parametrize("text,rights", [(DEPLOYS, "read"), (FILES[CI], "write")])
def test_a_run_that_could_deploy_is_never_started_again(hub, tmp_path, ends, text, rights):
    hub.rights = rights
    result, found = judged(hub, tmp_path, {CI: ends, SEC: [OK]}, BEFORE, files={**BREAKS, CI: text})
    assert result == "unknown" and "token may write" in found[CI][1] and not hub.posts


def test_a_workflow_that_no_person_read_is_never_started_again(hub, tmp_path):
    hub.entry["repeat"] = [SEC]
    result, found = judged(hub, tmp_path, {CI: [TEST_A, OK], SEC: [STOPPED, OK]}, BEFORE)
    assert result == "unknown" and "does not name it under repeat" in found[CI][1] and found[SEC][0] == "green"
    assert len(hub.posts) == 1


@pytest.mark.parametrize("later", [False, True], ids=["in the merge", "on main after it"])
@pytest.mark.parametrize("text", ["on:\n  workflow_run:\n    workflows: [ci]\n    types: [completed]\n",
                                  "on: [workflow_run]\n", "on: [\n"])
def test_nothing_is_started_again_when_another_workflow_may_follow(hub, tmp_path, text, later):
    new, real = {".github/workflows/after.yml": text}, hub.merge

    def merge(number):
        made = real(number)
        real(hub.open("later", new))
        return made

    if later:
        hub.merge = merge
        hub.on_main[2] = {}
    found = judged(hub, tmp_path, {CI: [TEST_A, OK], SEC: [OK]}, BEFORE, files=BREAKS if later else BREAKS | new)[1]
    assert found[CI][0] == "unknown" and "after.yml may start after it" in found[CI][1] and not hub.posts


def test_the_run_before_the_merge_is_not_repeated_when_it_could_deploy(hub, tmp_path):
    """Its older files would replace newer work. The merge itself takes the deploy out."""
    hub.merge(hub.open("deploys", {CI: DEPLOYS}))
    result, found = judged(hub, tmp_path, {CI: [TEST_A], SEC: [OK]}, files={**BREAKS, CI: FILES[CI]})
    assert result == "unknown" and "token may write" in found[CI][1]
    assert hub.posts == ["actions/runs/5/rerun-failed-jobs"]


def test_a_run_of_another_branch_or_event_does_not_count(hub, tmp_path):
    real = hub.merge

    def merge(number):
        made = real(number)
        hub.start(CI, made, [OK], branch="other", after=1)
        hub.start(CI, made, [OK], event="schedule", after=1)
        return made

    hub.merge = merge
    assert judged(hub, tmp_path, {CI: [TEST_A], SEC: [OK]}, BEFORE)[0] == "red_ours"


@pytest.mark.parametrize("text,files,expected", [
    ("on: push\n", ["a"], True), ("on: [pull_request]\n", ["a"], False),
    ("on:\n  push:\n    branches: [dev, 'release/**']\n", ["a"], False),
    ("on:\n  push:\n    branches-ignore: [main]\n", ["a"], False),
    ("on:\n  push:\n    paths: ['docs/**', '!docs/x/**']\n", ["docs/x/a.md"], False),
    ("on:\n  push:\n    paths: ['docs/**', '!docs/x/**', 'docs/x/a.md']\n", ["docs/x/a.md"], True),
    ("on:\n  push:\n    paths: ['**/*.py']\n", ["a.py"], True), ("on:\n  push:\n    paths: ['*.py']\n", ["b/a.py"], False),
    ("on:\n  push:\n    paths: ['a?.py']\n", ["b"], True), ("on:\n  push:\n    paths: ['!a']\n", ["a"], True),
    ("on:\n  push:\n    paths: docs\n", ["a"], True), ("on:\n  push:\n    paths: [b]\n    paths: [c]\n", ["a"], True),
    ("on:\n  push:\n    paths: [b]\n    paths-ignore: [a]\n", ["a"], True), ("on: {push: [\n", ["a"], True),
    ("on:\n  push:\n    tags: ['v*']\n", ["a"], False), ("on:\n  push:\n", ["a"], True)])
def test_a_filter_that_is_not_read_in_full_means_that_a_run_is_expected(text, files, expected):
    assert keep_judge.starts(text, "main", files) is expected


SKIPS_ONLY = """2026-12-24T17:37:58.1Z ________________ test_hold ________________
2026-12-24T17:37:58.2Z tests/test_a.py:7: in helper
2026-12-24T17:37:58.2Z tests/test_a.py:93: AssertionError
2026-12-24T17:37:58.3Z =========================== short test summary info ============================
2026-12-24T17:37:58.4Z SKIPPED [1] tests/test_c.py:107: macOS only
2026-12-24T17:37:58.5Z 1 failed, 6065 passed, 37 skipped in 273.28s (0:04:33)
"""


@pytest.mark.parametrize("log,names", [
    (SKIPS_ONLY, ["tests/test_a.py::test_hold"]), (SKIPS_ONLY.replace("1 failed", "2 failed"), None),
    ("", []), ("===== 3 passed, 1 xfailed in 0.1s =====", []),
    ("ERROR a.py - ImportError: no\n== 1 error in 0.1s ==", ["a.py"]), ("FAILED a.py::b - x", None),
    ("FAILED a.py::b\n1 failed in 1s\nFAILED c.py::d\n1 failed, 2 passed in 1s", ["a.py::b", "c.py::d"])])
def test_the_names_of_failed_tests_must_fit_their_count(log, names):
    assert keep_failures.failed_tests(log) == names


def test_the_tip_is_green_only_for_every_cause_and_when_it_stays(hub):
    hub.on_main[1] = {}
    tip = hub.merge(hub.open("x", {"a.py": "x = 1\n"}))
    hub.start(CI, tip, [OK], after=-3600)
    assert keep_judge.green_tip(hub.entry, [CI]) == (tip, {CI: tip})
    assert keep_judge.green_tip(hub.entry, [CI, SEC]) is None and keep_judge.green_tip(hub.entry, []) is None
    hub.start(SEC, tip, [AUDIT], after=-3600)
    assert keep_judge.green_tip(hub.entry, [CI, SEC]) is None
    assert keep_judge.green_tip(hub.entry, [CI, keep_judge.ANY]) is None
    tips = iter([tip, "d" * 40])
    hub.tip = lambda: next(tips)
    assert keep_judge.green_tip(hub.entry, [CI]) is None


def test_a_workflow_that_was_seen_stays_when_the_reads_fail(hub, tmp_path):
    """No filter expects it, but it ran: when nothing can be read any more, it is unknown and never left out."""
    seen = []
    hub.broken = lambda path: "event=push" in path and (seen.append(path) or len(seen) > 1)
    result, found = judged(hub, tmp_path, {".github/workflows/nightly.yml": [NEVER]}, files={"notes/a.md": "b\n"})
    assert (result, list(found)) == ("unknown", [".github/workflows/nightly.yml"])


def test_only_the_tries_since_the_merge_count_as_cancelled(hub, tmp_path):
    """The run before was repeated by a person already, so the first try of the job is its third one."""
    run = hub.start(CI, hub.first, [STOPPED, STOPPED, STOPPED, OK], after=-3600)
    run.update(attempt=2, starts=[run["started"]] * 2)
    assert judged(hub, tmp_path, {CI: [TEST_A], SEC: [OK]})[0] == "red_ours"
    assert hub.posts.count("actions/runs/1/rerun") == 2


@pytest.mark.parametrize("files,result", [({"notes/b.md": "b\n"}, "red_ours"), ({"b.py": "b = 1\n"}, "unknown"),
                                          ({".github/actions/x/action.yml": "a: 1\n"}, "unknown")])
def test_the_nearest_earlier_run_stands_for_commits_that_start_none(hub, tmp_path, files, result):
    """The commit before the merge has no run of security.yml, which only a .py file starts."""
    hub.start(SEC, hub.first, [OK], after=-3600)
    hub.on_main[1] = {}
    hub.merge(hub.open("later", files))
    assert judged(hub, tmp_path, {CI: [OK], SEC: [AUDIT]})[0] == result


def test_a_run_that_is_too_old_to_start_again_is_named(hub, tmp_path):
    hub.start(CI, hub.first, [OK], after=-31 * 86400)
    result, found = judged(hub, tmp_path, {CI: [TEST_A], SEC: [OK]})
    assert result == "unknown" and "older than 30 days" in found[CI][1] and "actions/runs/1/rerun" not in hub.posts


@pytest.mark.parametrize("ends,before,result", [([OK, OK], [OK], "green"), ([OK, TEST_A], [OK], "red_ours"),
                                                ([AUDIT, AUDIT, OK], [AUDIT], "green")])
def test_a_run_that_someone_starts_again_counts_only_with_its_newest_try(hub, tmp_path, monkeypatch, ends, before, result):
    """ci.yml has its result and a person starts it again, while security.yml still works."""
    def sleep(seconds):
        hub.later += seconds
        ci, slow = hub.runs[-2:]
        slow["minutes"] = 45
        if ci["attempt"] == len(ends) - 1 and hub.now() > ci["started"] + 15 * 60:
            ci.update(attempt=len(ends), started=hub.now())
            ci["starts"].append(hub.now())

    monkeypatch.setattr(keep_judge, "_sleep", sleep)
    said, found = judged(hub, tmp_path, {CI: ends, SEC: [OK]}, {CI: before, SEC: [OK]})
    assert (said, hub.runs[-2]["attempt"]) == (result, 3 if result != "green" else len(ends)), found
