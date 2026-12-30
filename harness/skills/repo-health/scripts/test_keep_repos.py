"""keep_repos.py refuses a wrong list of repos."""
import copy
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import keep_repos  # noqa: E402


RULES = {"never": [{"github": f"{keep_repos.account()}/never", "paths": ["/srv/never", "/srv/never-2"]}],
         "pr_only": [{"github": f"{keep_repos.account()}/careful", "paths": ["/srv/careful", "/srv/careful-2"]}],
         "exports": {"beta": [f"{keep_repos.account()}/beta-public", "main"]}, "states_before": {"alpha": [[], []]},
         "account": keep_repos.account(), "list_repo": f"{keep_repos.account()}/lists"}


@pytest.fixture
def rules(monkeypatch):
    monkeypatch.setattr(keep_repos, "private", lambda: RULES)


def entry(**over):
    base = {"name": "alpha", "path": "/srv/alpha", "github": f"{keep_repos.account()}/alpha",
            "default_branch": "main", "mode": "merge",
            "checks_proof": {"workflow": "ci.yml", "job": "test"}, "one_test": None,
            "repo_gate": None, "owner_paths": [], "docs": [], "reason": "tests run"}
    return {**base, **over}


def listing(*repos, excluded=()):
    return {"repos": list(repos), "excluded": list(excluded)}


def refused(data, why):
    with pytest.raises(ValueError, match=why):
        keep_repos.check(data)


def test_good_list_passes():
    other = entry(name="beta", path="/srv/beta", github=None, mode="branch-note",
                  checks_proof=None)
    assert keep_repos.check(listing(entry(), other))


def test_unknown_mode():
    refused(listing(entry(mode="force")), "unknown mode")


@pytest.mark.parametrize("reason", ["", "  ", None])
def test_missing_reason(reason):
    refused(listing(entry(reason=reason)), "no reason")


@pytest.mark.parametrize("field", ["repeat", "test_secrets"])
def test_the_two_lists_for_a_second_try_are_optional(field):
    assert keep_repos.check(listing(entry(**{field: ["a"]})))
    refused(listing(entry(**{field: "a"})), field)


def test_missing_field():
    row = entry()
    del row["reason"]
    refused(listing(row), "fields must be")


@pytest.mark.parametrize("proof", [None, {"job": "test"}, {"workflow": "ci.yml"},
                                   {"workflow": "ci.yml", "job": " "}])
def test_merge_without_workflow_and_job(proof):
    refused(listing(entry(checks_proof=proof)), "checks_proof")


@pytest.mark.parametrize("name", [f"{keep_repos.account()}/alpha", f"{keep_repos.account()}/ALPHA.git"])
def test_github_name_twice(name):
    refused(listing(entry(), entry(name="b", path="/srv/b", github=name)), "name appears twice")


def test_real_path_twice(tmp_path):
    (tmp_path / "real").mkdir()
    os.symlink(tmp_path / "real", tmp_path / "link")
    refused(listing(entry(path=str(tmp_path / "real")),
                    entry(name="b", github=f"{keep_repos.account()}/b", path=str(tmp_path / "link"))),
            "path appears twice")


@pytest.mark.parametrize("over", [
    {"github": f"{keep_repos.account()}/careful"},
    {"path": "/srv/careful"},
    {"path": "/srv/careful-2"},
])
@pytest.mark.parametrize("mode", ["merge", "branch-note"])
def test_a_pr_only_repo_never_merges(rules, over, mode):
    refused(listing(entry(mode=mode, **over)), "may only be pr-only")
    assert keep_repos.check(listing(entry(mode="pr-only", **over)))


@pytest.mark.parametrize("github", ["SomeOrg/alpha", None])
def test_merge_needs_the_personal_account(github):
    refused(listing(entry(github=github)), "personal account")


@pytest.mark.parametrize("over", [
    {"github": f"{keep_repos.account()}/never"},
    {"path": "/srv/never-2"},
    {"github": f"{keep_repos.account()}/work"},
    {"path": "/srv/work"},
])
def test_excluded_repo(rules, over):
    work = {"name": "work", "github": f"{keep_repos.account()}/work", "paths": ["/srv/work"], "reason": "not ours"}
    refused(listing(entry(mode="pr-only", **over), excluded=[work]), "excluded")


@pytest.mark.parametrize("text", [None, "{", "[]", '{"never": []}'])
def test_no_list_is_good_without_the_private_rules(tmp_path, monkeypatch, text):
    monkeypatch.setattr(keep_repos, "PRIVATE", tmp_path / "keep-private.json")
    if text is not None:
        keep_repos.PRIVATE.write_text(text, encoding="utf-8")
    keep_repos.private.cache_clear()
    with pytest.raises((OSError, ValueError)):
        keep_repos.check(listing(entry()))


def test_the_shipped_rules_hold():
    rules = keep_repos.private()
    for key, why in (("never", "excluded"), ("pr_only", "may only be pr-only")):
        for row in rules[key]:
            for over in ({"github": row["github"]}, *({"path": p} for p in row["paths"])):
                refused(listing(entry(**over)), why)


def test_excluded_entry_needs_a_reason():
    refused(listing(entry(), excluded=[{"name": "x", "github": None, "paths": []}]), "reason")


def test_command_line_refuses_a_broken_file(tmp_path, capsys):
    bad = tmp_path / "keep-repos.json"
    bad.write_text("{", encoding="utf-8")
    assert keep_repos.main([str(bad)]) == 1
    bad.write_text(json.dumps(listing(entry())), encoding="utf-8")
    assert keep_repos.main([str(bad)]) == 0


def test_shipped_list():
    data = keep_repos.load()
    modes = {r["name"]: r["mode"] for r in data["repos"]}
    careful = {r["github"].casefold() for r in keep_repos.private()["pr_only"]}
    assert {r["mode"] for r in data["repos"] if (r["github"] or "").casefold() in careful} == {"pr-only"}
    assert {modes[name] for name in keep_repos.private()["exports"]} == {"branch-note"}
    gearbox = copy.deepcopy(data["repos"][0])
    for path in ("CLAUDE.md", "rules/testing.md", "hooks/x.py", "settings.json",
                 "skills/pr/SKILL.md", "skills/pr/codex/references/a.md", "model-routing.yaml",
                 "skills/repo-health/keep-repos.json",
                 "skills/repo-health/scripts/test_keep_repos.py"):
        assert keep_repos.is_owner_path(gearbox, path), path
    assert not keep_repos.is_owner_path(gearbox, "scripts/coordinate_state.py")
