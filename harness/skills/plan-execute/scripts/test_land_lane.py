"""Invariant tests for land_lane: every repo shape routes to the lane the contract names.

Real git repos in tmp_path (no network: remotes are only configured, never contacted).
The matrix covers (is_git, has_writable_github_remote, has_pr_workflow, paths_match,
push_url_disabled, unreadable_yaml) against an oracle written from contract §19.1.
"""
import importlib.util
import itertools
import json
import os
import subprocess
from pathlib import Path

import pytest

import land_lane as ll

MWG_PATH = Path(__file__).resolve().parents[3] / "scripts" / "merge_when_green.py"
_spec = importlib.util.spec_from_file_location("mwg_reference", MWG_PATH)
assert _spec is not None and _spec.loader is not None
mwg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mwg)

GH_URL = "git@github.com:acme/app.git"
PR_FILTERED = "on:\n  pull_request:\n    paths:\n      - 'src/**'\njobs:\n  t:\n    runs-on: x\n"
PUSH_ONLY = "on:\n  push:\n    branches: [main]\njobs:\n  t:\n    runs-on: x\n"


@pytest.fixture(autouse=True)
def quiet_git(monkeypatch, tmp_path):
    """No user or system git config leaks in (insteadOf rewrites, hooks), and git never
    climbs out of tmp_path looking for a repository."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@example.com")


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def make_repo(path, *, is_git=True, remotes=(), workflows=None, unreadable=False, commit=True):
    """remotes: (name, url, push_url_or_None) tuples. workflows: {file name: text}.
    commit: the workflows are committed, so HEAD (what is pushed) matches the disk."""
    path.mkdir(parents=True)
    if is_git:
        git(path, "init", "-q", "-b", "main")
        for name, url, push in remotes:
            git(path, "remote", "add", name, url)
            if push:
                git(path, "remote", "set-url", "--push", name, push)
    wdir = path / ".github" / "workflows"
    if workflows or unreadable:
        wdir.mkdir(parents=True)
    for name, text in (workflows or {}).items():
        (wdir / name).write_text(text)
    if unreadable:
        (wdir / "broken.yml").write_bytes(b"\xff\xfe\x00on: pull_request\n")
    if is_git and commit:
        git(path, "add", "-A")
        git(path, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "base")
    return path


def canned_git(top):
    """A git edge that answers like a clean checkout at `top` with one GitHub `origin`, its
    HEAD holding the workflow files on disk: the trigger tests below run hundreds of cases
    and spend no time starting git."""
    wdir = Path(top) / ".github" / "workflows"
    names = sorted(p.name for p in wdir.iterdir()) if wdir.is_dir() else []

    def run(args, cwd):
        if args[0] in ("status", "ls-files"):
            return 0, "", ""
        if args[0] == "ls-tree":
            return 0, "".join(f"100644 blob 0\t.github/workflows/{n}\0" for n in names), ""
        if args[0] == "show":
            return 0, (Path(top) / args[1].removeprefix("HEAD:")).read_text(), ""
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return 0, f"{top}\n", ""
        if args == ["remote"]:
            return 0, "origin\n", ""
        if args[:3] == ["remote", "get-url", "--push"]:
            return 0, f"{GH_URL}\n", ""
        raise AssertionError(f"unexpected git call {args}")
    return run


def workflow_dir(path, workflows):
    (path / ".github" / "workflows").mkdir(parents=True)
    for name, text in workflows.items():
        (path / ".github" / "workflows" / name).write_text(text)
    return path


def oracle(is_git, github, has_pr, match, disabled, unreadable):
    if not is_git:
        return ll.LANE_SKIP
    if unreadable:
        return ll.LANE_PARK
    if github and not disabled and has_pr and match:
        return ll.LANE_PR
    return ll.LANE_LOCAL


MATRIX = list(itertools.product([True, False], repeat=6))


@pytest.mark.parametrize("is_git,github,has_pr,match,disabled,unreadable", MATRIX)
def test_invariant_matrix(tmp_path, is_git, github, has_pr, match, disabled, unreadable):
    remotes = []
    if github or disabled:  # disabled without github = a cleanroom export remote (example-project)
        url = GH_URL if github else "/srv/export/brain.git"
        remotes.append(("origin", url, "DISABLED://export-only" if disabled else None))
    wfs = {"ci.yml": PR_FILTERED if has_pr else PUSH_ONLY}
    root = make_repo(tmp_path / "r", is_git=is_git, remotes=remotes, workflows=wfs, unreadable=unreadable)
    changed = ["src/a.py"] if match else ["docs/readme.md"]
    got = ll.classify(root, changed, slug="demo")
    assert got["lane"] == oracle(is_git, github, has_pr, match, disabled, unreadable), got
    if got["lane"] == ll.LANE_PR:
        assert got["matched_workflows"] == [".github/workflows/ci.yml"]
        assert got["github_repo"] == "acme/app"
    if unreadable and is_git:
        assert got["reason"] == "unreadable-workflow"
        assert got["unreadable_workflows"] == [".github/workflows/broken.yml"]


def test_matrix_oracle_reaches_every_lane():
    """Known positive for the matrix: each lane is expected somewhere, so no lane is vacuous."""
    assert {oracle(*row) for row in MATRIX} == {ll.LANE_PR, ll.LANE_LOCAL, ll.LANE_SKIP, ll.LANE_PARK}


@pytest.mark.parametrize("remotes,workflows,changed,lane,reason", [
    ([("origin", GH_URL, None)], {"v.yml": "on:\n  pull_request:\n"}, ["any.py"], "pr", "pr-workflow-matched"),
    ([("origin", "git@example.com:x/y.git", "DISABLED://x")], {"v.yml": PR_FILTERED}, ["src/a.py"],
     "local", "push-disabled"),
    ([], {"v.yml": PR_FILTERED}, ["src/a.py"], "local", "no-remote"),
    ([("origin", GH_URL, None)], {}, ["src/a.py"], "local", "no-pr-workflow"),
    ([("origin", GH_URL, None)], {"v.yml": PR_FILTERED}, ["docs/a.md"], "local", "no-matching-pr-workflow"),
    ([("origin", "git@gitlab.com:x/y.git", None)], {"v.yml": PUSH_ONLY}, ["src/a.py"], "local", "not-github"),
    ([("origin", GH_URL, None)], {"v.yml": "on:\n  push:\n    branches: [pull_request]\n"}, ["a.py"],
     "local", "no-pr-workflow"),
    ([("origin", GH_URL, None)], {"v.yml": "on:\n  push:\n    branches:\n      - pull_request\n"}, ["a.py"],
     "local", "no-pr-workflow"),
    ([("origin", "git@gitlab.com:x/y.git", None)], {"v.yml": PR_FILTERED}, ["src/a.py"], "park", "remote-unrecognised"),
    ([("origin", "git@github-work:acme/app.git", None)], {"v.yml": PR_FILTERED}, ["docs/a.md"],
     "park", "remote-unrecognised"),
])
def test_named_repo_shapes(tmp_path, remotes, workflows, changed, lane, reason):
    """The four shapes the plan names: GitHub+matching CI, push-disabled (example-project),
    zero or unmatched CI (example-transcripts, a docs-only diff), plus a non-GitHub remote."""
    got = ll.classify(make_repo(tmp_path / "r", remotes=remotes, workflows=workflows), changed, slug="s")
    assert (got["lane"], got["reason"]) == (lane, reason), got


def test_non_git_folder_skips(tmp_path):
    got = ll.classify(make_repo(tmp_path / "plain", is_git=False), ["a.py"])
    assert (got["lane"], got["reason"]) == ("non-git", "non-git")


def test_missing_root_parks_not_skips(tmp_path):
    """A path that is not there is an error, never 'non-git' (which would skip the land)."""
    got = ll.classify(tmp_path / "gone", ["a.py"])
    assert (got["lane"], got["reason"]) == ("park", "git-error")


def test_git_failure_parks(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": PR_FILTERED})

    def broken(args, cwd):
        if args[0] == "remote":
            return 1, "", "fatal: boom"
        return ll.run_git(args, cwd)

    got = ll.classify(root, ["src/a.py"], git=broken)
    assert (got["lane"], got["reason"]) == ("park", "git-error")
    assert "boom" in got["error"]


def test_unreadable_github_parent_parks(tmp_path):
    """A `.github` folder that cannot be searched is "cannot tell", never "no workflows"."""
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"ci.yml": "on: pull_request\n"})
    assert ll.classify(root, ["a.py"])["lane"] == "pr"  # known positive before the chmod
    gh = root / ".github"
    gh.chmod(0)
    try:
        if os.access(gh / "workflows", os.F_OK):
            pytest.skip("running as a user who can search mode-000 folders")
        got = ll.classify(root, ["a.py"])
    finally:
        gh.chmod(0o755)
    assert (got["lane"], got["reason"]) == ("park", "unreadable-workflow"), got
    assert got["unreadable_workflows"] == [".github/workflows"]


def test_unreadable_by_permission_parks(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": PR_FILTERED})
    f = root / ".github" / "workflows" / "v.yml"
    f.chmod(0)
    try:
        if os.access(f, os.R_OK):
            pytest.skip("running as a user who can read mode-000 files")
        got = ll.classify(root, ["src/a.py"])
    finally:
        f.chmod(0o644)
    assert (got["lane"], got["reason"]) == ("park", "unreadable-workflow")


@pytest.mark.parametrize("shape", ["dir-named-yml", "dangling-symlink", "folder-is-a-file"])
def test_other_unreadable_shapes_park(tmp_path, shape):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)])
    gh = root / ".github"
    gh.mkdir()
    if shape == "folder-is-a-file":
        (gh / "workflows").write_text("not a folder")
    else:
        (gh / "workflows").mkdir()
        target = gh / "workflows" / "x.yml"
        if shape == "dir-named-yml":
            target.mkdir()
        else:
            target.symlink_to(tmp_path / "nowhere.yml")
    got = ll.classify(root, ["src/a.py"])
    assert (got["lane"], got["reason"]) == ("park", "unreadable-workflow"), got


def test_unreadable_parks_even_when_another_workflow_matches(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)],
                     workflows={"v.yml": "on: pull_request\n"}, unreadable=True)
    assert ll.classify(root, ["src/a.py"])["lane"] == "park"


@pytest.mark.parametrize("remotes,want_remote,lane,reason", [
    ([("upstream", GH_URL, None)], "upstream", "pr", "pr-workflow-matched"),
    ([("origin", GH_URL, "DISABLED://x"), ("gh", GH_URL, None)], "gh", "pr", "pr-workflow-matched"),
    ([("a", GH_URL, None), ("b", GH_URL, None)], None, "park", "remote-ambiguous"),
    ([("a", GH_URL, "DISABLED://x"), ("b", GH_URL, "DISABLED://y")], None, "local", "push-disabled"),
])
def test_remote_choice(tmp_path, remotes, want_remote, lane, reason):
    root = make_repo(tmp_path / "r", remotes=remotes, workflows={"v.yml": "on: pull_request\n"})
    got = ll.classify(root, ["x.py"])
    assert (got["remote"], got["lane"], got["reason"]) == (want_remote, lane, reason), got


def test_one_disabled_push_url_among_several_is_push_disabled(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": "on: pull_request\n"})
    git(root, "remote", "set-url", "--add", "--push", "origin", GH_URL)
    git(root, "remote", "set-url", "--add", "--push", "origin", "DISABLED://half")
    got = ll.classify(root, ["x.py"])
    assert (got["lane"], got["reason"], got["push_disabled_remotes"]) == ("local", "push-disabled", ["origin"])


@pytest.mark.parametrize("url,want", [
    ("git@github.com:acme/app.git", "acme/app"),
    ("https://github.com/acme/app", "acme/app"),
    ("https://token@github.com/acme/app.git", "acme/app"),
    ("ssh://git@github.com/acme/app.git", "acme/app"),
    ("https://github.com/acme/app/", "acme/app"),
    ("https://www.github.com/acme/app", "acme/app"),
    ("ssh://git@ssh.github.com:443/acme/app.git", "acme/app"),
    ("git@github-work:acme/app.git", None),
    ("https://gitlab.com/acme/app.git", None),
    ("https://github.com.evil.io/acme/app", None),
    ("DISABLED://export-only", None),
    ("", None),
])
def test_github_repo_parse(url, want):
    assert ll.github_repo(url) == want


def test_plan_record_is_left_out_of_the_match(tmp_path):
    wf = "on:\n  pull_request:\n    paths:\n      - '_plans/**'\n"
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": wf})
    mixed = ["_plans/demo/PLAN.html", "docs/a.md"]
    got = ll.classify(root, mixed, slug="demo")
    assert (got["lane"], got["changed"]) == ("local", ["docs/a.md"])
    other_plan = ["_plans/other/PLAN.html", "docs/a.md"]
    assert ll.classify(root, other_plan, slug="demo")["lane"] == "pr"
    record_only = ["_plans/demo/PLAN.html"]
    got = ll.classify(root, record_only, slug="demo")
    assert (got["lane"], got["changed"]) == ("pr", record_only)


WORKFLOW_CORPUS = [
    "on: pull_request\n",
    "on: [push, pull_request]\n",
    "on:\n  push:\n",
    "on:\n  pull_request_target:\n",
    "# on: pull_request\non:\n  push:\n",
    "on:\n  push:\njobs:\n  a:\n    steps:\n      - run: echo pull_request\n",
    "on:\n  push:\n    branches: [pull_request]\n",
    "on: {push: {branches: [main]}}\n",
    PR_FILTERED,
    "on:\n  pull_request:\n    paths:\n      - '**.md'\n      - 'docs/*'\n",
    "on:\n  pull_request:\n    paths-ignore:\n      - 'docs/**'\n",
    "on:\n  pull_request:\n    branches:\n      - release\n",
    "on:\n  pull_request:\n    types:\n      - opened\n      - synchronize\n",
    "on:\n  pull_request:\n    paths: ['src/**']\n",
    "on:\n  pull_request:\n    paths:\n      - 'src/**'\n      - '!src/gen/**'\n",
    "on: {pull_request: {paths: ['src/**']}}\n",
]
CHANGE_SETS = [["src/a.py"], ["docs/readme.md"], ["README.md"], ["src/gen/x.py"], ["docs/sub/x.md"], ["docs/a b.md"]]


@pytest.mark.parametrize("pair", list(itertools.combinations(range(len(WORKFLOW_CORPUS)), 2)))
def test_pr_lane_never_leaves_the_helper_waiting(tmp_path, pair):
    """The invariant that matters: on a PR Lane pick, the unchanged merge helper expects
    exactly the matched workflows, so it never polls to its timeout on one GitHub will not
    start, and never merges past one GitHub does start."""
    texts = {f"w{i}.yml": WORKFLOW_CORPUS[i] for i in pair}
    root = workflow_dir(tmp_path / "r", texts)
    for changed in CHANGE_SETS:
        got = ll.classify(root, changed, target="main", git=canned_git(root))
        if got["lane"] == "pr":
            seen = ll.helper_changed(changed)
            helper = [f".github/workflows/{n}" for n, t in sorted(texts.items()) if mwg.is_expected(t, seen)]
            assert sorted(got["matched_workflows"]) == helper, (got, changed)


def test_corpus_reaches_every_outcome(tmp_path):
    """Known positive: the pairs above hit the PR Lane, the Local Lane and both parks."""
    seen = set()
    for pair in itertools.combinations(range(len(WORKFLOW_CORPUS)), 2):
        root = workflow_dir(tmp_path / f"r{pair[0]}-{pair[1]}", {f"w{i}.yml": WORKFLOW_CORPUS[i] for i in pair})
        for changed in CHANGE_SETS:
            seen.add(ll.classify(root, changed, target="main", git=canned_git(root))["reason"])
    assert {"pr-workflow-matched", "no-matching-pr-workflow", "no-pr-workflow",
            "unsupported-filter", "helper-disagrees"} <= seen


def test_one_line_list_of_plain_branch_names_is_read():
    head = "on:\n  pull_request:\n    "
    for value, want in [("[main, master]", ["main", "master"]), ("['main', \"release/1.x\"]", ["main", "release/1.x"])]:
        for key in ("branches", "branches-ignore"):
            assert ll.read_trigger(f"{head}{key}: {value}\n") == {key: want}
    assert ll.read_trigger(f"{head}types: [opened, synchronize, ready_for_review]\n") == {
        "types": ["opened", "synchronize", "ready_for_review"]
    }
    for bad in ["branches: [main, 'rel/*']", "branches: [main,]", "branches: []", "branches: [[main]]",
                "branches: ['a,b']", "branches: [main] # x", "branches: main", "branches: [main]\n      - dev",
                "paths: [src/a.py]", "types: [opened, 'a*']"]:
        with pytest.raises(ll.Unsupported):
            ll.read_trigger(f"{head}{bad}\n")


@pytest.mark.parametrize("target,lane,reason", [
    ("master", "pr", "pr-workflow-matched"), ("dev", "local", "no-matching-pr-workflow")])
def test_one_line_branch_list_picks_the_lane(tmp_path, target, lane, reason):
    wf = "on:\n  push:\n    branches: [master]\n  pull_request:\n    branches: [main, master]\n"
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": wf})
    got = ll.classify(root, ["a.py"], target=target)
    assert (got["lane"], got["reason"]) == (lane, reason), got


def test_helper_is_the_base_helper():
    """land_lane uses merge_when_green.is_expected as it is: two arguments, no target."""
    assert ll.is_expected is ll._MWG.is_expected
    assert mwg.is_expected("on:\n  push:\n    branches: [pull_request]\n", ["a"]) is True


@pytest.mark.parametrize("wf,changed,target,lane,reason", [
    # round-1 faults: an inline list or an include-then-exclude list on a docs-only diff never gives pr
    ("on:\n  pull_request:\n    paths: ['src/**']\n", ["docs/x.md"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths: [\"src/**\"]\n", ["docs/x.md"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request: {paths: ['src/**']}\n", ["docs/x.md"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n      - 'src/**'\n      - '!src/gen/**'\n", ["docs/x.md"], "main",
     "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    paths:\n      - 'src/**'\n      - '!src/gen/**'\n", ["src/gen/a.py"], "main",
     "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    paths:\n      - 'src/**'\n      - '!src/gen/**'\n", ["src/a.py"], "main",
     "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    paths:\n      - '!src/gen/**'\n", ["src/a.py"], "main",
     "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n      - !src/gen/**\n", ["src/a.py"], "main",
     "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths: ['src/**', '!src/owner''s/**']\n", ["src/owner's/a.py"], "main",
     "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n      - 'src/owner''s/**'\n", ["src/owner's/a.py"], "main",
     "park", "unsupported-filter"),
    ("on: {pull_request: {}}\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n    - 'src/**'\n", ["src/a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n      - '**/README.md'\n", ["README.md"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    paths:\n      - '**/README.md'\n", ["docs/sub/README.md"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    paths:\n      - '**/README.md'\n", ["docs/other.md"], "main", "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    paths:\n      - src/?.py\n", ["src/a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    types: [opened, synchronize]\n", ["a.py"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    types: [opened, synchronize, ready_for_review]\n    paths:\n      - 'apps/api/**'\n      - '!**/*.md'\n      - '!apps/api/.test_durations'\n",
     ["apps/api/app/main.py"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    types: [opened, synchronize, ready_for_review]\n    paths:\n      - 'apps/api/**'\n      - '!**/*.md'\n      - '!apps/api/.test_durations'\n",
     ["apps/api/README.md", "apps/api/.test_durations"], "main", "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    types:\n      - synchronize\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    types:\n      - labeled\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("\N{ZERO WIDTH NO-BREAK SPACE}on:\n  pull_request:\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  'pull_request':\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("on: &ev pull_request\n", ["a.py"], "main", "park", "unsupported-filter"),
    ("on:\n  pull_request:\n    paths:\n      - \"docs/Guide Setup.md\"\n", ["docs/Guide Setup.md"], "main",
     "park", "unsupported-filter"),
    # plain shapes are read
    ("on:\n  pull_request:\n    paths:\n      - 'src/**'\n", ["docs/x.md"], "main", "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    paths:\n      - 'src/**'\n", ["src/a.py"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    branches:\n      - release\n", ["a.py"], "main", "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    branches:\n      - main\n", ["a.py"], "main", "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    branches:\n      - main\n", ["a.py"], None, "park", "target-branch-unknown"),
    ("on:\n  pull_request:\n    types:\n      - opened\n      - synchronize\n", ["a.py"], "main",
     "pr", "pr-workflow-matched"),
    ("on:\n  pull_request:\n    paths-ignore:\n      - 'docs/**'\n", ["docs/x.md"], "main",
     "local", "no-matching-pr-workflow"),
    ("on:\n  pull_request:\n    paths-ignore:\n      - 'docs/**'\n", ["src/a.py"], "main", "pr", "pr-workflow-matched"),
    # a push-only workflow is never PR CI, even with a branch named pull_request
    ("on:\n  push:\n    branches: [pull_request]\n", ["a.py"], "main", "local", "no-pr-workflow"),
    ("on: {push: {branches: [main]}}\n", ["a.py"], "main", "local", "no-pr-workflow"),
])
def test_filter_shapes_route(tmp_path, wf, changed, target, lane, reason):
    """Lane outcomes: a shape the strict reader cannot read parks; none takes the PR Lane."""
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"w.yml": wf})
    got = ll.classify(root, changed, target=target)
    assert (got["lane"], got["reason"]) == (lane, reason), got


@pytest.mark.parametrize("extra,changed,reason", [
    ("on:\n  push:\n    branches: [pull_request]\n", ["a.py"], "helper-disagrees"),
    ("on:\n  pull_request:\n    paths-ignore:\n      - 'docs/**'\n", ["docs/x.md"], "helper-disagrees"),
    ("on:\n  pull_request:\n    branches:\n      - release\n", ["a.py"], "helper-disagrees"),
    ("on:\n  pull_request:\n    paths:\n      - 'docs/a.md'\n", ["docs/a.md"], "pr-workflow-matched"),
])
def test_helper_disagreement_parks(tmp_path, extra, changed, reason):
    """Beside a matching workflow, one the unchanged helper would expect but GitHub would not
    run parks the land, so the helper never waits on it to its timeout."""
    wfs = {"a.yml": "on: pull_request\n", "b.yml": extra}
    got = ll.classify(make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows=wfs),
                      changed, target="main")
    assert got["reason"] == reason, got
    if reason == "helper-disagrees":
        assert (got["lane"], got["helper_disagrees"]) == ("park", [".github/workflows/b.yml"])


def test_helper_view_of_a_spaced_filename(tmp_path):
    """The helper splits the PR file listing on whitespace; the check uses that same view, so
    a workflow GitHub runs but the helper would not wait for parks."""
    assert ll.helper_changed(["docs/Guide Setup.md", "a.py"]) == ["docs/Guide", "Setup.md", "a.py"]
    wfs = {"a.yml": "on: pull_request\n", "b.yml": "on:\n  pull_request:\n    paths:\n      - 'docs/*.md'\n"}
    got = ll.classify(make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows=wfs),
                      ["docs/Guide Setup.md"], target="main")
    assert (got["lane"], got["reason"]) == ("park", "helper-disagrees"), got


def test_target_branch_from_base(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)])
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(root, "config", k, v)
    git(root, "commit", "-q", "--allow-empty", "-m", "base2")
    assert ll.target_branch(root, "origin/main") == "main"
    assert ll.target_branch(root, "main") == "main"
    assert ll.target_branch(root, "upstream/main") is None
    assert ll.target_branch(root, "deadbeef") is None


def test_changed_files_lists_both_rename_sides(tmp_path):
    root = make_repo(tmp_path / "r")
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(root, "config", k, v)
    (root / "old.py").write_text("x = 1\n" * 20)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", "plan")
    git(root, "mv", "old.py", "new.py")
    (root / "docs").mkdir()
    (root / "docs" / "a b.md").write_text("hi\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "plan")
    assert sorted(ll.changed_files(root, "main")) == ["docs/a b.md", "new.py", "old.py"]
    with pytest.raises(ll.LaneError):
        ll.changed_files(root, "no-such-ref")


def fake_gh(monkeypatch, rows, code=0):
    """Answer `gh` at the subprocess edge; git stays real. Returns the argv lists gh got."""
    real, seen = subprocess.run, []

    def run(argv, *a, **kw):
        if argv[0] != "gh":
            return real(argv, *a, **kw)
        seen.append(argv)
        return subprocess.CompletedProcess(argv, code, "".join(json.dumps(r) + "\n" for r in rows), "boom" if code else "")
    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_cli_prints_the_lane(tmp_path, capsys, monkeypatch):
    fake_gh(monkeypatch, [])
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": PR_FILTERED})
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(root, "config", k, v)
    git(root, "checkout", "-qb", "plan")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("x\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "plan")
    assert ll.main([str(root), "--base", "main", "--slug", "demo"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["lane"], out["changed"]) == ("pr", ["src/a.py"])
    assert ll.main([str(root), "--base", "nope"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "git-error"


PR_OPEN = "on: pull_request\n"


def gh_repo(tmp_path, workflows):
    return make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows=workflows)


@pytest.mark.parametrize("change,changed,disk_lane", [
    # an uncommitted new workflow with a pull_request trigger: the disk says pr, HEAD says local
    ("add", ["src/a.py"], "pr"),
    # an uncommitted edit that drops the paths filter: the disk says pr, HEAD says local
    ("drop-filter", ["docs/a.md"], "pr"),
    # a committed PR workflow deleted on disk: the disk says local, HEAD says pr
    ("delete", ["src/a.py"], "local"),
    # git hides the edit from git status (sparse checkout, skip-worktree)
    ("skip-worktree", ["docs/a.md"], "pr"),
])
def test_workflows_are_read_from_head_and_drift_parks(tmp_path, change, changed, disk_lane):
    """The lane is judged on HEAD, the commit that is pushed. Any way the folder on disk can
    differ from it parks, whichever lane the disk alone would give."""
    committed = {"add": PUSH_ONLY, "delete": PR_OPEN}.get(change, PR_FILTERED)
    root = gh_repo(tmp_path, {"ci.yml": committed})
    head_lane = ll.classify(root, changed)["lane"]
    assert head_lane == {"pr": "local", "local": "pr"}[disk_lane]  # known positive: clean HEAD
    wdir = root / ".github" / "workflows"
    if change == "add":
        (wdir / "pr.yml").write_text(PR_OPEN)
    elif change == "delete":
        (wdir / "ci.yml").unlink()
    else:
        if change == "skip-worktree":
            git(root, "update-index", "--skip-worktree", ".github/workflows/ci.yml")
        (wdir / "ci.yml").write_text(PR_OPEN)
    got = ll.classify(root, changed)
    assert (got["lane"], got["reason"]) == ("park", "workflow-not-committed"), got
    assert got["workflow_drift"], got


def test_workflow_missing_on_disk_only_parks(tmp_path):
    """A committed workflow git does not show as deleted (skip-worktree, then removed) parks."""
    root = gh_repo(tmp_path, {"ci.yml": PR_OPEN, "b.yml": PUSH_ONLY})
    git(root, "update-index", "--skip-worktree", ".github/workflows/ci.yml")
    (root / ".github" / "workflows" / "ci.yml").unlink()
    got = ll.classify(root, ["a.py"])
    assert (got["lane"], got["reason"], got["workflow_drift"]) == \
        ("park", "workflow-not-committed", [".github/workflows/ci.yml"]), got


def test_git_cannot_read_a_committed_workflow_parks(tmp_path):
    root = gh_repo(tmp_path, {"ci.yml": PR_OPEN})

    def no_show(args, cwd):
        return (1, "", "fatal: bad object") if args[0] == "show" else ll.run_git(args, cwd)

    got = ll.classify(root, ["a.py"], git=no_show)
    assert (got["lane"], got["reason"], got["unreadable_workflows"]) == \
        ("park", "unreadable-workflow", [".github/workflows/ci.yml"]), got


def test_no_head_commit_parks(tmp_path):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"ci.yml": PR_OPEN}, commit=False)
    got = ll.classify(root, ["a.py"])
    assert (got["lane"], got["reason"]) == ("park", "git-error"), got


@pytest.mark.parametrize("filler,slug,lane,reason", [
    (["docs/d%d.md" % i for i in range(3000)], None, "park", "diff-too-large"),
    (["_plans/demo/r%d.md" % i for i in range(3000)], "demo", "park", "diff-too-large"),
    (["docs/d%d.md" % i for i in range(2999)], None, "pr", "pr-workflow-matched"),
])
def test_path_filter_on_a_diff_over_3000_files_parks(tmp_path, filler, slug, lane, reason):
    """GitHub matches path filters against the first 3000 files only, so src/app.py may be
    past the cut: park. The count is of the full list, plan records included."""
    root = gh_repo(tmp_path, {"ci.yml": PR_FILTERED})
    got = ll.classify(root, [*filler, "src/app.py"], slug=slug, target="main")
    assert (got["lane"], got["reason"]) == (lane, reason), (got["lane"], got["reason"])


# --- faults carried from the s01 review -------------------------------------------------

def commit_identity(root):
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(root, "config", k, v)


def test_cli_from_a_subfolder_with_diff_relative_reads_whole_paths(tmp_path, capsys, monkeypatch):
    fake_gh(monkeypatch, [])
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": PR_FILTERED})
    commit_identity(root)
    git(root, "config", "diff.relative", "true")
    git(root, "checkout", "-qb", "plan")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("x\n")
    (root / "docs").mkdir()
    (root / "docs" / "d.md").write_text("x\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "plan")
    assert ll.main([str(root / "docs"), "--base", "main"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["lane"], sorted(out["changed"])) == ("pr", ["docs/d.md", "src/a.py"])


ESCAPED_ON = '"' + chr(92) + 'x6fn"'  # YAML reads this key as `on`


@pytest.mark.parametrize("text", [
    ESCAPED_ON + ': [pull_request]\nenv:\n  X: "a\non: push"\n',
    "{" + ESCAPED_ON + ': pull_request, a: "\non: push\n}\n',
    'name: "x\non: push\n"\n' + ESCAPED_ON + ": [pull_request]\n",
    "a: [\non: push\n]\n" + ESCAPED_ON + ": pull_request\n",
])
def test_a_nested_column_zero_on_line_parks(tmp_path, text):
    got = ll.classify(make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": text}),
                      ["a.py"], target="main")
    assert (got["lane"], got["reason"]) == ("park", "unsupported-filter"), got


@pytest.mark.parametrize("head", [
    "name: Bob's CI  # note\nrun-name: ${{ github.actor }} runs\n",
    '---\nname: "CI: full"\npermissions: {}\n',
    "env:\n  - a\n  X: [a, b]\n  Y:\n",
])
def test_ordinary_lines_above_on_are_read(head):
    assert ll.read_trigger(head + "on: pull_request\n") == {}


@pytest.mark.parametrize("link", [".github", ".github/workflows"])
def test_a_dangling_workflow_folder_symlink_parks(tmp_path, link):
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)])
    (root / link).parent.mkdir(exist_ok=True)
    (root / link).symlink_to(tmp_path / "gone")
    got = ll.classify(root, ["a.py"], target="main")
    assert (got["lane"], got["reason"]) == ("park", "unreadable-workflow"), got


V = ".github/workflows/v.yml"


@pytest.mark.parametrize("rows,code,lane,reason", [
    ([{"path": V, "state": "active"}], 0, "pr", "pr-workflow-matched"),
    ([], 0, "pr", "pr-workflow-matched"),  # new in this pull request: GitHub lists it later
    ([{"path": V, "state": "disabled_manually"}], 0, "park", "workflow-disabled"),
    ([{"path": V, "state": "disabled_inactivity"}], 0, "park", "workflow-disabled"),
    ([{"path": ".github/workflows/other.yml", "state": "disabled_manually"}], 0, "pr", "pr-workflow-matched"),
    ([], 1, "park", "workflow-state-unknown"),
])
def test_a_switched_off_workflow_parks(monkeypatch, rows, code, lane, reason):
    seen = fake_gh(monkeypatch, rows, code)
    got = ll.require_active_workflows({"lane": "pr", "reason": "pr-workflow-matched",
                                       "github_repo": "acme/app", "waited_workflows": [V]})
    assert (got["lane"], got["reason"]) == (lane, reason) and "repos/acme/app/actions/workflows" in seen[0][3]


@pytest.mark.parametrize("old,new,lane", [
    ("src/a.py", "docs/a.py", "park"),   # only the old path matches the filter
    ("docs/a.py", "src/a.py", "pr"),     # the new path matches: both views agree
    ("src/a.py", "src/b.py", "pr"),
])
def test_a_rename_that_changes_what_the_helper_waits_for_parks(tmp_path, capsys, monkeypatch, old, new, lane):
    fake_gh(monkeypatch, [])
    root = make_repo(tmp_path / "r", remotes=[("origin", GH_URL, None)], workflows={"v.yml": PR_FILTERED})
    commit_identity(root)
    (root / old).parent.mkdir(exist_ok=True)
    (root / old).write_text("x = 1\n" * 20)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base2")
    git(root, "checkout", "-qb", "plan")
    (root / new).parent.mkdir(exist_ok=True)
    git(root, "mv", old, new)
    git(root, "commit", "-qm", "plan")
    assert ll.renamed_from(root, "main") == [old]
    got = ll.classify_range(root, "main")
    assert got["lane"] == lane and (lane != "park" or got["reason"] == "helper-disagrees"), got
