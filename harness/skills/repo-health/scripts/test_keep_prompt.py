"""keep.py prompt prints the whole weekly job; the text names only what keep.py and followup.py have."""
import re
import subprocess
import sys

import keep
import keep_log
import keep_merge
import keep_owner
import keep_repos
import pytest

TEXT = keep.JOB.read_text(encoding="utf-8")
SPANS = re.findall(r"`([^`]+)`", TEXT)
MD = "skills/repo-health/references/keep.md"
SKILL_MD = "skills/repo-health/SKILL.md"
SKILL = keep.JOB.parents[1].joinpath("SKILL.md").read_text(encoding="utf-8")


def printed(capsys, *args):
    assert keep.main(["prompt", *args]) == 0
    return capsys.readouterr().out


def helped(capsys, command):
    with pytest.raises(SystemExit) as end:
        keep.main([command, "--help"])
    assert end.value.code == 0, command
    return set(re.findall(r"--[a-z][a-z-]*", capsys.readouterr().out))


def test_the_prompt_holds_each_limit_and_each_repo(capsys):
    out = printed(capsys)
    listing = keep_repos.load()
    for entry in listing["repos"]:
        assert f"- {entry['name']}: mode {entry['mode']}," in out
    for row in listing["excluded"]:
        assert row["name"] in out
    for limit in ("4 hours, 3 repairs in each repo, 12 in all", "less than 100 minutes", "up to 20 minutes",
                  "at most 15 lines", "8 days from today", "The run lock lasts 5 hours",
                  f"{keep_merge.REPO_MERGES} merges in each repo, {keep_merge.RUN_MERGES} in all",
                  f"{keep_merge.RUN_CI} CI runs", "last 60 minutes of the lock"):
        assert limit in out, limit
    assert not out.startswith("DRY RUN")


def test_a_dry_run_of_named_repos(capsys):
    one, two, other = [r["name"] for r in keep_repos.load()["repos"]][:3]
    out = printed(capsys, "--dry-run", "--repos", f"{one},{two}")
    assert out.startswith("DRY RUN")
    assert f"- {one}: mode" in out and f"- {two}: mode" in out and f"- {other}" not in out


def test_an_unknown_repo_is_refused(capsys):
    assert keep.main(["prompt", "--repos", "your-private-harness,nobody"]) == 1
    assert "nobody" in capsys.readouterr().err


@pytest.mark.planted(MD, "`keep.py settle`.\n\n## What", "`keep.py finish`.\n\n## What")
def test_each_command_and_option_of_the_text_exists(capsys):
    own, seen = set(), set()
    for span in SPANS:
        found = re.search(r"keep\.py ([a-z-]+)", span)
        if found:
            options = helped(capsys, found[1])
            assert set(re.findall(r"--[a-z][a-z-]*", span)) <= options, span
            seen.add(found[1])
    for command in ("look", "start", "settle", "open", "prove", "review", "merge", "revert", "done", "end"):
        own |= helped(capsys, command)
    for span in SPANS:
        if span.startswith("--"):
            assert span.split()[0] in own, span
    assert {"look", "start", "settle", "open", "merge", "done", "end"} <= seen


@pytest.mark.planted(MD, "followup.py close <id> --result", "followup.py close <id> --reason")
def test_each_followup_call_of_the_text_exists():
    calls = [s for s in SPANS if "followup.py" in s and " " in s]
    assert calls
    for span in calls:
        command = span.split("followup.py ")[1].split()[0]
        out = subprocess.run([sys.executable, str(keep_owner.FOLLOWUP), command, "--help"], capture_output=True,
                             text=True, check=True, timeout=60).stdout
        assert set(re.findall(r"--[a-z][a-z-]*", span)) <= set(re.findall(r"--[a-z][a-z-]*", out)), span


@pytest.mark.planted(MD, "Two standing rules do not apply", "Two standing rules apply")
def test_the_first_lines_set_the_two_standing_rules_aside():
    first = "\n".join(TEXT.split("\n")[:4])
    for words in ('do not apply to this job: "after opening a PR, run merge_when_green.py"',
                  '"deploy merged gearbox changes at once"', "only with `keep.py merge`", "only with `keep.py open`"):
        assert words in first


@pytest.mark.planted(SKILL_MD, "names `keep` runs only `keep`", "names `keep` runs only `health`")
def test_a_headless_run_that_names_keep_runs_only_keep():
    assert "A headless run that names `keep` runs only `keep`, not `health`, and asks nothing." in SKILL


@pytest.mark.planted(SKILL_MD, "Pass `--dry-run` and `--repos <name,name>` on", "Ignore other arguments and go on")
def test_the_keep_route_passes_on_dry_run_and_repos():
    row = next(line for line in SKILL.splitlines() if line.startswith("| `keep` |"))
    assert "Pass `--dry-run` and `--repos <name,name>` on to that command" in row


def run(capsys, possible, *refused, merged=False):
    token = keep_log.start()["token"]
    if merged:
        keep_log.append("merge_result", run=token[:8], repo="your-private-harness", pr=1, result="merged")
    capsys.readouterr()
    extra = [part for number in refused for part in ("--refused", str(number))]
    assert keep.main(["end", "--token", token, "--possible", str(possible), *extra]) == 0
    return capsys.readouterr().out


def test_two_quiet_runs_name_the_condition_that_refused_most(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(keep_log, "DIR", tmp_path)
    assert run(capsys, 2, 6) == ""
    out = run(capsys, 3, 6, 4)
    assert out.startswith("Two runs in a row merged nothing") and "6 (tests_ran)" in out
    end = keep_log.read()[-1]
    assert (end["possible"], end["merged"], end["refused"]) == (3, 0, [6, 4])


@pytest.mark.parametrize("second", [{"possible": 0}, {"possible": 2, "merged": True}])
def test_a_run_without_waiting_work_or_with_a_merge_is_not_quiet(monkeypatch, capsys, tmp_path, second):
    monkeypatch.setattr(keep_log, "DIR", tmp_path)
    run(capsys, 2, 6)
    assert run(capsys, **second) == ""
