"""keep.py look on recorded answers: no network, and a failed read is never ok."""
import base64
import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import keep  # noqa: E402
import keep_look  # noqa: E402
import keep_repos  # noqa: E402

HEAD, OLD = "b8fadf43" + "0" * 32, "d0ead1a4" + "0" * 32
EXPORTS = keep_repos.private()["exports"]
EXPORTED = next(iter(EXPORTS))
ENTRY = {"name": "alpha", "path": "/nowhere/alpha", "github": f"{keep_repos.account()}/alpha",
         "default_branch": "main"}


NUMBERS = itertools.count(1)


def run_row(conclusion="success", day="2026-12-27", sha=HEAD, event="push", status="completed"):
    return {"id": next(NUMBERS), "conclusion": conclusion, "status": status, "event": event, "head_sha": sha,
            "created_at": f"{day}T03:02:30Z"}


def flow(name="ci", state="active", path=None):
    return {"id": name, "name": name, "state": state,
            "path": path or f".github/workflows/{name}.yml"}


def flows(*rows, total=None):
    return {"total_count": len(rows) if total is None else total, "workflows": list(rows)}


def pull(number=1, login="app/dependabot", head="dependabot/pip/x", **over):
    return {"number": number, "title": "Bump x", "author": {"login": login},
            "headRefName": head, "createdAt": "2026-12-01T00:00:00Z", "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"conclusion": "SUCCESS"}], "closingIssuesReferences": [],
            "isCrossRepository": False, **over}


def issue(number, title="t"):
    return {"number": number, "title": title, "createdAt": "2026-12-01T00:00:00Z",
            "url": f"https://github.com/{keep_repos.account()}/alpha/issues/{number}"}


class Fake:
    """Answers by the kind of read. A value: an object, text, an int (HTTP status) or a raise."""

    status = 200

    def __init__(self, **over):
        self.calls = []
        self.answers = {
            "commit": {"sha": HEAD},
            "workflows": flows(flow()),
            "runs": {"total_count": 1, "workflow_runs": [run_row()]},
            "folder": [{"path": ".github/workflows/ci.yml"}],
            "file": "on:\n  push:\n    branches: [main]\n",
            "pr": [], "issue": [], "dependabot": [], "code-scanning": [],
            "secret-scanning": [], "refs": [], "git": "refs/heads/master\n", **over}

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        url = argv[-1]
        if argv[0] == "git":
            key = "git"
        elif argv[1] in ("pr", "issue"):
            key = argv[1]
        else:
            key = next(k for part, k in (
                ("/commits/", "commit"), ("/runs?", "runs"), ("/actions/workflows?", "workflows"),
                ("/contents/.github/workflows?", "folder"), ("/contents/", "file"),
                ("matching-refs", "refs"),
                ("dependabot/alerts", "dependabot"), ("code-scanning", "code-scanning"),
                ("secret-scanning", "secret-scanning")) if part in url)
        value = self.answers[key]
        if callable(value):
            value = value(url)
        if isinstance(value, tuple):                  # exit 0 with something on stderr
            return 0, *value
        if value == "timeout":
            raise subprocess.TimeoutExpired(argv, timeout)
        if isinstance(value, int):
            return 1, "", f"gh: refused (HTTP {value})"
        if key == "file" and isinstance(value, str):
            raw = value.encode()
            value = {"content": base64.b64encode(raw).decode(), "size": len(raw)}
        head = ""
        if value == "full":
            head = f'Link: <{url}>; rel="next"\r\n'      # a list that never ends
            value = []
        out = value if isinstance(value, str) else json.dumps(value)
        if "-i" in argv:
            out = f"HTTP/2.0 {self.status} OK\r\n{head}\r\n{out}"
        return 0, out, ""


def states(fake, entry=ENTRY):
    return keep_look.look_repo(keep_look.Reader(fake, pause=0), entry)["states"]


READS = {"main": "runs", "updates": "pr", "alerts": "dependabot", "issues": "issue",
         "job": "refs"}
FULL = {"runs": {"total_count": 500, "workflow_runs": [run_row("cancelled")]},
        "pr": [pull()] * 200, "issue": [{"number": 1}] * 200, "dependabot": "full",
        "refs": "full"}
FAULTS = {"empty": lambda key: "", "error": lambda key: 502, "timeout": lambda key: "timeout",
          "bad json": lambda key: "<html>", "full page": FULL.get}


@pytest.mark.parametrize("state", keep_look.STATES)
def test_success_is_ok(state):
    assert states(Fake())[state]["state"] == "ok"


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("state", keep_look.STATES)
def test_failed_read_is_not_checked(state, fault):
    key = READS[state]
    got = states(Fake(**{key: FAULTS[fault](key)}))[state]
    assert got["state"] == "not checked", got
    assert got["lines"]                                 # the cause is named


@pytest.mark.parametrize("answer,tries", [(502, 4), ("timeout", 4), (403, 1), (404, 1)])
def test_only_network_faults_are_retried(answer, tries):
    fake = Fake(refs=answer)
    states(fake)
    assert sum("matching-refs" in c[-1] for c in fake.calls) == tries


def test_used_up_time_is_not_checked():
    got = keep_look.look_repo(keep_look.Reader(Fake(), seconds=0), ENTRY)["states"]
    assert {got[s]["state"] for s in keep_look.STATES} == {"not checked"}


def main_of(runs, total=None, **over):
    answer = {"total_count": total or len(runs), "workflow_runs": runs}
    return states(Fake(runs=answer, **over))["main"]


# Recorded 2026-12-27 from the workflows of two repos.
@pytest.mark.parametrize("days,green,since", [
    (("27", "26", "25", "24"), "23", "2026-12-24"),
    (("27", "24", "22"), "21", "2026-12-22"),
])
def test_recorded_red_is_found(days, green, since):
    runs = [run_row("failure", f"2026-12-{d}", event="schedule") for d in days]
    runs.append(run_row("success", f"2026-12-{green}", event="schedule"))
    got = main_of(runs)
    assert got["state"] == "off" and f"red since {since}" in got["lines"][0]
    assert HEAD[:8] in got["lines"][0]


def test_cancelled_is_neither_green_nor_red():
    assert main_of([run_row("cancelled"), run_row("failure", "2026-12-26")])["state"] == "off"
    assert main_of([run_row("cancelled"), run_row("success", sha=OLD)])["state"] == "not checked"
    assert main_of([run_row("cancelled")])["state"] == "not checked"


def test_newer_commit_without_a_finished_run():
    runs = [run_row("success", sha=OLD)]
    assert main_of(runs)["state"] == "not checked"
    assert main_of(runs, file=502)["state"] == "not checked"
    scheduled = "on:\n  schedule:\n    - cron: '1 1 * * *'\n"
    assert main_of(runs, file=scheduled)["state"] == "ok"
    red = [run_row("failure", sha=OLD)]                 # stays red when no push would start it
    assert main_of(red, file=scheduled)["state"] == "off"


@pytest.mark.parametrize("path,state", [
    ("dynamic/dependabot/dependabot-updates", "ok"),
    ("dynamic/dependency-graph/auto-submission", "ok"),
    ("dynamic/github-code-scanning/codeql", "not checked"),
    ("dynamic/something-new/x", "not checked"),
])
def test_only_named_github_jobs_excuse_a_missing_run(path, state):
    got = main_of([run_row("success", sha=OLD)], workflows=flows(flow("gh", path=path)))
    assert got["state"] == state


@pytest.mark.parametrize("status,conclusion", [("in_progress", None), ("completed", "cancelled")])
def test_a_run_on_the_head_outranks_what_the_file_seems_to_say(status, conclusion):
    runs = [run_row(conclusion, status=status), run_row("success", sha=OLD)]
    assert main_of(runs, file="on:\n  schedule:\n    - cron: '1 1 * * *'\n")["state"] \
        == "not checked"


SCHEDULED = "on:\n  schedule:\n    - cron: '1 1 * * *'\n"


def history(page, on_head=(), since=(), total=500, short=0):
    """A workflow with `total` runs of which GitHub gives `page`, and the two short lists."""
    def answer(url):
        rows = on_head if "&head_sha=" in url else since if "&created=" in url else None
        if isinstance(rows, int):
            return rows
        return {"total_count": total if rows is None else len(rows) + short,
                "workflow_runs": list(page if rows is None else rows)}
    return answer


GREEN, OLD_GREEN = run_row(), run_row(sha=OLD)
ONE_OLD_GREEN = {"total_count": 1, "workflow_runs": [OLD_GREEN]}


def beside_green(runs=ONE_OLD_GREEN, **over):
    """State of main when another workflow is green on the head, so a dropped `ci` reads ok."""
    def answer(url):
        if "/good/" in url:
            return {"total_count": 1, "workflow_runs": [GREEN]}
        return runs(url) if callable(runs) else runs
    fake = Fake(**{"workflows": flows(flow("good"), flow()), "runs": answer, "file": SCHEDULED,
                   **over})
    return states(fake)["main"]["state"]


@pytest.mark.parametrize("runs,file", [
    (history([GREEN], [GREEN], [GREEN]), SCHEDULED),
    (history([OLD_GREEN], [], [OLD_GREEN]), SCHEDULED),
])
def test_a_long_history_is_ok_when_both_short_lists_are_whole(runs, file):
    fake = Fake(runs=runs, file=file)
    assert states(fake)["main"]["state"] == "ok"
    assert any("created=%3E%3D2026-12-27T03%3A02%3A30Z" in c[-1] for c in fake.calls)
    assert any(f"head_sha={HEAD}" in c[-1] for c in fake.calls)


def test_a_run_that_fails_again_between_the_two_reads_is_red():
    again = {**GREEN, "conclusion": "failure"}
    assert states(Fake(runs=history([GREEN], [GREEN], [again])))["main"]["state"] == "off"


# A green newest page of a cut history proves nothing by itself.
@pytest.mark.parametrize("runs", [
    history([OLD_GREEN], [], [OLD_GREEN], short=1),         # both short lists are cut too
    history([OLD_GREEN], [], []),                           # a valid answer that says nothing
    history([OLD_GREEN], 502, [OLD_GREEN]),
    history([OLD_GREEN], [], 502),
    history([OLD_GREEN], [], 404),
    history([OLD_GREEN], [run_row("cancelled")], [OLD_GREEN]),      # a run the page left out
    history([OLD_GREEN], [run_row(None, status="queued")], [OLD_GREEN]),
    history([run_row("cancelled", sha=OLD)]),
    lambda url: {"total_count": 0, "workflow_runs": [OLD_GREEN]},   # a count that does not match
    lambda url: {"workflow_runs": [OLD_GREEN]},                     # no count at all
])
def test_a_cut_history_is_never_ok(runs):
    assert beside_green(runs) == "not checked"


def test_a_cut_history_can_still_be_red():
    red = run_row("failure")
    assert states(Fake(runs=history([red], 502, 502)))["main"]["state"] == "off"
    newer = [run_row("failure", "2026-12-28", OLD), OLD_GREEN]      # the page came too early
    got = states(Fake(runs=history([OLD_GREEN], [], newer), file=SCHEDULED))["main"]
    assert got["state"] == "off" and "red since 2026-12-28" in got["lines"][0]


MAIN_READS = ("commit", "workflows", "runs", "folder", "file")


@pytest.mark.parametrize("fault", [301, 400, 401, 403, 404, 410, 422, 429, 500, 503, "timeout",
                                   "", "<html>", [], {}, None])
@pytest.mark.parametrize("key", MAIN_READS)
def test_no_failed_read_of_main_is_explained_away(key, fault):
    assert beside_green() == "ok"                           # so each read below decides
    assert beside_green(**{key: fault}) == "not checked"


LINKED = {"issue": [issue(5)], "pr": [
    pull(login="your-github-user", head="fix", closingIssuesReferences=[{"url": issue(5)["url"]}])]}


@pytest.mark.parametrize("fault", [403, 404, 500, "timeout", "", "<html>", {}, None])
@pytest.mark.parametrize("state,key", [
    ("updates", "pr"), ("alerts", "dependabot"), ("alerts", "code-scanning"),
    ("alerts", "secret-scanning"), ("issues", "issue"), ("issues", "pr"), ("job", "refs"),
    ("job", "pr"), ("job", "git")])
def test_no_failed_read_of_another_state_is_explained_away(state, key, fault):
    entry = {**ENTRY, "name": EXPORTED, "github": None} if key == "git" else ENTRY
    fake = Fake(**LINKED)
    assert states(fake, entry)[state]["state"] == "ok"
    if key == "git" and not isinstance(fault, (int, str)):
        return                                              # git answers no JSON
    fake.answers[key] = "" if (key, fault) == ("git", "<html>") else fault
    assert states(fake, entry)[state]["state"] == "not checked"


@pytest.mark.parametrize("status", [202, 204, 206, 304])
def test_only_http_200_is_an_answer(status):
    fake = Fake()
    fake.status = status
    got = states(fake)
    assert {got[s]["state"] for s in ("main", "alerts", "job")} == {"not checked"}


def test_a_removed_workflow_needs_a_whole_folder_list_without_it():
    red = {"total_count": 1, "workflow_runs": [run_row("failure", sha=OLD)]}
    other = [{"path": ".github/workflows/good.yml"}]
    assert beside_green(red) == "off"
    assert beside_green(red, folder=other) == "ok"
    assert beside_green(red, folder=other * 1000) == "not checked"
    # A path outside the folder cannot be missing from it.
    outside = flows(flow("good"), flow(path="elsewhere/ci.yml"))
    assert beside_green(red, folder=other, workflows=outside, file=404) == "not checked"


@pytest.mark.parametrize("over", [
    {"workflows": flows(flow("good"), flow(), total=3)},                # cut list of workflows
    {"workflows": flows(flow("good"), flow(state="disabled_inactivity"))},
    {"commit": {"sha": None}}, {"commit": {"sha": "b8fadf43"}},
    {"file": {"content": base64.b64encode(b"on: schedule").decode(), "size": 400}},
    {"file": {"content": "", "size": 2_000_000}},                       # GitHub's answer over 1 MB
])
def test_a_part_or_a_missing_field_of_main_is_never_ok(over):
    assert beside_green(**over) == "not checked"


@pytest.mark.parametrize("conclusion,state", [
    ("cancelled", "not checked"), ("action_required", "not checked"), (None, "not checked"),
    ("skipped", "ok")])                                     # GitHub had nothing to run
def test_a_workflow_whose_runs_never_gave_a_verdict(conclusion, state):
    runs = {"total_count": 1, "workflow_runs": [run_row(conclusion, sha=OLD)]}
    assert beside_green(runs) == state


@pytest.mark.parametrize("rollup", [None, [{"conclusion": "SUCCESS"}] * 100])
def test_checks_that_were_not_read_are_named(rollup):
    got = states(Fake(pr=[pull(statusCheckRollup=rollup)]))["updates"]
    assert "checks not checked" in got["lines"][1]


def test_pull_request_runs_from_a_fork_main_do_not_count():
    assert main_of([run_row("failure", event="pull_request"), run_row()])["state"] == "ok"


def test_one_red_workflow_wins_over_an_unread_one():
    two = flows(flow("a"), flow("b"))
    got = states(Fake(workflows=two, runs=lambda url: 502 if "/workflows/a/" in url else {
        "total_count": 1, "workflow_runs": [run_row("failure")]}))["main"]
    assert got["state"] == "off"
    assert [line.split(":")[0] for line in got["lines"]] == ["b", "a"]


@pytest.mark.parametrize("on", [
    "on: schedule",
    "on: [pull_request, workflow_dispatch]  # no push here",
    "on:\n  - pull_request\n  - release # the repo's own",
    "on:\n- schedule",
    "on:\n  # the repo's own\n  schedule:\n  - cron: '1 1 * * *'\n  workflow_dispatch:\n"
    "    inputs:\n      push:\n        type: string",
    "'on':\r\n    workflow_call: {}",
    "on:\n  push:\n    tags: ['v*']\n  workflow_dispatch:",
    "on:\n  push: # release tags\n    tags:\n    - 'v*'\n    tags-ignore:\n      - 'v0*'\n"
    "  pull_request:\n    paths: ['a']",
    "on: {schedule: [{cron: '1 1 * * *'}]}",
    "on :\n  schedule:",
    "x-t: &t [schedule]\non: *t",
    'on:\n  workflow_dispatch:\n    inputs:\n      x:\n        description: "a\n  push: b"',
])
def test_a_file_without_a_branch_push_excuses(on):
    assert keep_look.no_push_trigger(f"name: x\n{on}\njobs:\n  x: {{}}\n")


# One case per way a push trigger, or an unread one, could pass for "no push".
@pytest.mark.parametrize("on", [
    "on: push",
    "on: [schedule, push]",
    "on:\n  - push",
    "on:\n  push:\n    paths-ignore: ['*.py']",          # filters are not read
    "on:\n  push:\n    tags: ['v*']\n    branches: [main]",     # tags beside a branch filter
    "on:\n  push:\n    tags: ['v*']\n    paths: ['a']",
    "on:\n  push:\n    tags: ['v*']\n    \"branches\": [main]",
    "on:\n  push:\n    tags: ['v*']\n    <<: *filters",
    "on:\n  push:\n      tags: ['v*']\n    branches: [main]",    # uneven indent
    "on:\n  push: *filters\n    tags: ['v*']",
    "on:\n  push:\n  - tags: ['v*']",                        # a list, not filters
    "on:\n  push:\n\ttags: ['v*']",
    "on:\n  push:",
    "on:\n  schedule:\n  push :",                          # space before the colon
    "on:\n  \"push\":",                                     # quoted key
    "on:\n  ? push\n  : {}",                               # complex key
    "on:\n  <<: *triggers",                                # merge key
    "on:\n  schedule:\n  *alias : {}",
    "on: *triggers",                                       # alias as value
    "on: &t\n  push:",                                     # anchor as value
    "on: {push: {}}",                                      # flow mapping
    "on: [schedule,\n  push]",                             # list over two lines
    "on: schedule\n  push",                                # value that goes on
    "on:\n    schedule:\n  push:",                         # uneven indent
    "on:\n\tpush:",                                        # tab
    "on:\n  - schedule\n  - push # the repo's own",
    "on:\n  - schedule\n    push",                         # item that goes on
    "on:\n  schedule:\u2028  push:",                       # a line break only YAML sees
    "on:\n  schedule:\r  push:",
    "on:\n  workflow_run:\n    workflows: [ci]",           # follows a workflow a push starts
    "on:\n  some_new_event:",
    "on: schedule\non: push",                              # two `on:` keys
    "on: schedule\n\"on\": push",
    "on:\n  push:\n    tags: ['v*']\n  push:",              # a repeated key inside
    "x-t: &t [push]\non: *t",                              # alias to a push
    "on:\n  push:\n    tags:",                             # an empty filter filters nothing
    "on:\n  push: {}",
    "on: {}",
    "<<: *base",
    'on:\n  workflow_dispatch:\n    inputs:\n      x:\n        description: "a\nb"\n  push:',
    # A quoted text over two lines whose second line looks like the next root key.
    'on:\n  workflow_dispatch:\n    description: "a\n      jobs: b"\n  push:',
    'on:\n  workflow_dispatch:\n    description: "a\njobs: b"\n  push:',
    "on:",
    "on: []",
])
def test_a_push_or_an_unread_trigger_never_excuses(on):
    got = main_of([run_row("success", sha=OLD)], file=f"name: x\n{on}\njobs:\n  x: {{}}\n")
    assert got["state"] == "not checked"


@pytest.mark.parametrize("text", ["- on", "on", "on: [", "[" * 5000, "a: 1\n---\non: schedule"])
def test_a_file_that_is_no_workflow_never_excuses(text):
    assert main_of([run_row("success", sha=OLD)], file=text)["state"] == "not checked"


def test_without_a_yaml_parser_a_missing_run_is_not_checked(monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    got = main_of([run_row("success", sha=OLD)], file="on: schedule\n")
    assert got["state"] == "not checked" and "PyYAML is missing" in got["lines"][0]


@pytest.mark.parametrize("has_yaml,starts", [pytest.param(None, 1, marks=pytest.mark.planted(
    "skills/repo-health/scripts/keep.py", "if found.returncode == 0:", "if found.returncode == 9:")), pytest.param(object(), 0, marks=pytest.mark.planted(
    "skills/repo-health/scripts/keep.py", 'if importlib.util.find_spec("yaml") or not PYRES.exists()', "if not PYRES.exists()"))])
def test_command_starts_again_under_a_python_with_yaml(monkeypatch, has_yaml, starts):
    started = []
    monkeypatch.setattr(keep.importlib.util, "find_spec", lambda name: has_yaml)
    monkeypatch.setattr(keep.os, "execv", lambda py, argv: started.append(py))
    keep.need_yaml()
    # In an empty home no Python has PyYAML, so there is nothing to start.
    found = keep.PYRES.exists() and subprocess.run([str(keep.PYRES), "yaml"], capture_output=True).returncode == 0
    assert len(started) == (starts if found else 0)
    for py in started:
        subprocess.run([py, "-c", "import yaml"], check=True)


def alert(level, ghsa):
    return {"security_advisory": {"severity": level, "ghsa_id": ghsa, "cve_id": None},
            "dependency": {"package": {"name": "pkg"}}}


def test_alerts_by_level_minus_live_accepted_risks(tmp_path):
    row = {"package": "", "kind": "advisory", "reason": "r", "ruling": "w",
           "accepted_on": "2026-01-01", "review_by": "2999-01-01", "fix_available": False,
           "accept_despite_fix": False}
    risks = tmp_path / ".claude" / "health" / "accepted-risks.json"
    risks.parent.mkdir(parents=True)
    risks.write_text(json.dumps([{**row, "id": "GHSA-a", "expires": "2999-01-01"},
                                 {**row, "id": "GHSA-b", "expires": "2020-01-01"}]),
                     encoding="utf-8")
    found = [alert("high", "GHSA-a"), alert("high", "GHSA-b"), alert("low", "GHSA-c")]
    got = states(Fake(dependabot=found), {**ENTRY, "path": str(tmp_path)})["alerts"]
    assert got["state"] == "off"
    assert got["lines"][0] == "2 open, 1 high, 1 low"
    assert "dependabot: 3 open" in got["lines"]


@pytest.mark.parametrize("content", ["<broken", "{}", '[{"id": "x"}]'])
def test_unreadable_risk_list_is_never_ok(tmp_path, content):
    risks = tmp_path / ".claude" / "health" / "accepted-risks.json"
    risks.parent.mkdir(parents=True)
    risks.write_text(content, encoding="utf-8")
    got = states(Fake(), {**ENTRY, "path": str(tmp_path)})["alerts"]
    assert got["state"] == "not checked", got
    assert any("accepted-risks.json" in line for line in got["lines"])


@pytest.mark.planted("skills/repo-health/scripts/keep_look.py", "closingIssuesReferences,isCrossRepository", "body")
@pytest.mark.parametrize("named_by", [
    {"closingIssuesReferences": [
        {"number": 5, "url": "https://github.com/other/repo/issues/5"}]},
    {"body": "fixes #5"},                               # free text, in every form, is not read
    {"title": "fix #5"},
    {"body": "see [#5](https://github.com/other/repo/issues/5)"},
    {"body": "see [#5][up]\n\n[up]: https://github.com/other/repo/issues/5"},
    {"body": '<a href="https://redirect.github.com/o/r/issues/5">#5</a>'},
])
def test_only_githubs_own_link_to_this_repo_hides_an_issue(named_by):
    fake = Fake(pr=[pull(login="your-github-user", head="fix") | named_by], issue=[issue(5)])
    assert states(fake)["issues"]["state"] == "off"
    args = [arg for call in fake.calls for arg in call]
    assert args
    assert all("body" not in arg for arg in args)


def test_own_closing_reference_names_the_issue():
    ref = {"number": 5, "url": f"https://github.com/{keep_repos.account()}/alpha/issues/5"}
    fake = Fake(pr=[pull(closingIssuesReferences=[ref])],
                issue=[issue(5)])
    assert states(fake)["issues"]["state"] == "ok"


def test_a_git_warning_means_the_branch_list_is_not_whole():
    warned = ("refs/heads/master\n", "warning: ignoring broken ref refs/heads/keep/x\n")
    got = states(Fake(git=warned), {**ENTRY, "name": EXPORTED, "github": None})["job"]
    assert got["state"] == "not checked"
    assert "broken ref" in got["lines"][0]


def test_disabled_alert_service_is_not_zero():
    got = states(Fake(**{"code-scanning": 403}))["alerts"]
    assert got["state"] == "not checked"
    assert any("code-scanning not checked" in line for line in got["lines"])


def test_updates_issues_and_job_off():
    pulls = [pull(mergeable="CONFLICTING", statusCheckRollup=[{"conclusion": "FAILURE"}]),
             pull(2, "your-github-user", "keep/fix", closingIssuesReferences=[{"url": issue(5)["url"]}])]
    got = states(Fake(pr=pulls, issue=[issue(n, "t\x1b[31m") for n in (5, 6)],
        refs=[{"ref": "refs/heads/keep/fix"}]))
    assert "checks fail, conflict" in got["updates"]["lines"][1]
    assert got["issues"]["lines"][0] == "1 open without a pull request"
    assert "\x1b" not in got["issues"]["lines"][1]
    assert got["job"]["lines"] == ["branch keep/fix", "pull request #2: Bump x"]


def test_repo_without_remote_reads_the_export_and_git():
    fake = Fake(git="refs/heads/master\nrefs/heads/keep/a\nrefs/remotes/x/keep/b\n")
    entry = {**ENTRY, "name": EXPORTED, "github": None, "default_branch": "master"}
    got = states(fake, entry)
    assert got["main"]["state"] == "ok"
    assert got["issues"]["lines"] == ["none kept there"]
    assert got["job"]["state"] == "off" and len(got["job"]["lines"]) == 2
    assert any(EXPORTS[EXPORTED][0] in c[-1] for c in fake.calls)


def test_reads_only():
    fake = Fake(runs={"total_count": 1, "workflow_runs": [run_row(sha=OLD)]})
    states(fake)
    states(fake, {**ENTRY, "name": EXPORTED, "github": None})
    for argv in fake.calls:
        assert argv[:2] in (["gh", "api"], ["gh", "pr"], ["gh", "issue"], ["git", "-C"])
        assert not {"-X", "--method", "-f", "-F", "--field", "--input"} & set(argv)
        assert argv[:2] == ["gh", "api"] or argv[2] == "list" or argv[3] == "for-each-ref"


@pytest.mark.planted("skills/repo-health/scripts/keep_look.py", 'look_repo(reader, e), listing["repos"]',
                     'look_repo(reader, e), listing["repos"][1:]')
def test_command_prints_every_repo_of_the_list(monkeypatch, capsys):
    monkeypatch.setattr(keep_look, "_run", lambda argv, timeout: (1, "", "HTTP 401"))
    monkeypatch.setattr(keep_look.Reader.__init__, "__defaults__", (keep_look._run, 170, 0))
    assert keep.main(["look", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    names = [r["name"] for r in keep.keep_repos.load()["repos"]]
    assert [r["name"] for r in report["repos"]] == names
    assert report["repos"]
    assert all(set(r["states"]) == set(keep_look.STATES) for r in report["repos"])
