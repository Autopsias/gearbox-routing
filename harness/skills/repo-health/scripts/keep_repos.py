#!/usr/bin/env python3
"""Reader of skills/repo-health/keep-repos.json: the repos the weekly job looks after.

load() returns the whole file or raises ValueError. It never returns part of a wrong file.
Command line: keep_repos.py [file] prints one line per repo; exit 1 when refused.
"""
import os
import sys
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path

from common import loads

FILE = Path(__file__).resolve().parent.parent / "keep-repos.json"
MODES = ("merge", "pr-only", "branch-note")
FIELDS = ("name", "path", "github", "default_branch", "mode", "checks_proof",
          "one_test", "repo_gate", "owner_paths", "docs", "reason")
# optional. repeat: the workflows that a person read and that deploy and publish nothing; the job starts no other one
# again. test_secrets: the names of secrets that only tests read; a workflow with another one is not started again
OPTIONAL = ("repeat", "test_secrets")
# Rules that hold whatever keep-repos.json says. They name private repos, so keep that file out of a public repository.
# never: excluded even when the list loses them. pr_only: the job never merges there. account: the owner's GitHub
# account. list_repo: the repo whose main holds keep-repos.json. Never read these two from the environment: an agent sets that.
PRIVATE = FILE.with_name("keep-private.json")
RULES = ("never", "pr_only", "exports", "states_before", "account", "list_repo")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _texts(value):
    return isinstance(value, list) and all(_text(v) for v in value)


def _need(ok, name, why):
    if not ok:
        raise ValueError(f"keep-repos: {name}: {why}")


def _gh(name):
    """GitHub names ignore case, and `x.git` is `x`."""
    return name.strip().strip("/").lower().removesuffix(".git") if name else None


def _real(path):
    # casefold: the Mac file system ignores case.
    return os.path.realpath(os.path.expanduser(path)).casefold()


@cache
def private():
    """The whole file or an error: without its rules no list is good."""
    data = loads(PRIVATE.read_text(encoding="utf-8"))
    _need(isinstance(data, dict) and all(data.get(k) for k in RULES), PRIVATE.name, f"needs {', '.join(RULES)}")
    return data


def account():
    """An organization can have a merge queue, and the merge script cannot use one: so only this account."""
    return _gh(private()["account"])


def check(data):
    never, pr_only = private()["never"], private()["pr_only"]
    _need(isinstance(data, dict), "file", "not an object")
    repos, excluded = data.get("repos"), data.get("excluded")
    _need(isinstance(repos, list) and repos, "file", "no list of repos")
    _need(isinstance(excluded, list), "file", "no list of excluded repos")
    bad_names, bad_paths = set(), set()
    for row in [*excluded, *never]:
        _need(isinstance(row, dict) and _texts(row.get("paths"))
              and (row.get("github") is None or _text(row["github"])), "excluded", "bad entry")
        _need(row in never or (_text(row.get("name")) and _text(row.get("reason"))),
              "excluded", "name or reason missing")
        bad_names.add(_gh(row.get("github")))
        bad_paths.update(_real(p) for p in row["paths"])
    bad_names.discard(None)
    pr_names, pr_paths = {_gh(r["github"]) for r in pr_only}, {_real(p) for r in pr_only for p in r["paths"]}
    names, paths = set(), set()
    for entry in repos:
        _need(isinstance(entry, dict), "file", "a repo entry is not an object")
        name = entry.get("name")
        _need(_text(name), "file", "a repo has no name")
        _need(set(entry) - set(OPTIONAL) == set(FIELDS), name, f"fields must be exactly {', '.join(FIELDS)}")
        _need(all(_texts(entry.get(k, [])) for k in OPTIONAL), name, "repeat and test_secrets must be lists of text")
        mode, github, proof = entry["mode"], entry["github"], entry["checks_proof"]
        _need(mode in MODES, name, f"unknown mode {mode!r}")
        _need(_text(entry["reason"]), name, "no reason")
        _need(_text(entry["path"]) and _text(entry["default_branch"]), name, "no path or branch")
        _need(github is None or _text(github), name, "github must be a name or null")
        _need(all(entry[k] is None or _text(entry[k]) for k in ("one_test", "repo_gate")),
              name, "one_test and repo_gate must be text or null")
        _need(_texts(entry["owner_paths"]) and _texts(entry["docs"]),
              name, "owner_paths and docs must be lists of text")
        _need(proof is None or (isinstance(proof, dict) and _text(proof.get("workflow"))
              and _text(proof.get("job"))), name, "checks_proof needs a workflow and a job")
        github, path = _gh(github), _real(entry["path"])
        _need(github not in bad_names and path not in bad_paths, name, "this repo is excluded")
        _need(github not in names, name, "GitHub name appears twice")
        _need(path not in paths, name, "path appears twice")
        if github:
            names.add(github)
        paths.add(path)
        if github in pr_names or path in pr_paths:
            _need(mode == "pr-only", name, "this repo may only be pr-only")
        if mode == "merge":
            _need(proof is not None, name, "mode merge without checks_proof")
            _need(github and github.split("/")[0] == account(),
                  name, f"mode merge needs a repo of the personal account {account()}")
    return data


def load(file=None):
    # OSError and a decode error stay visible: a list that cannot be read is no list.
    return check(loads(Path(file or FILE).read_text(encoding="utf-8")))


def is_owner_path(entry, changed):
    """True when the job may change this path only in a pull request that waits.
    owner_paths are fnmatch patterns on the repo-relative path; `*` also crosses `/`."""
    return any(fnmatchcase(changed, pattern) for pattern in entry["owner_paths"])


def main(argv):
    try:
        data = load(*argv[:1])
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    for entry in data["repos"]:
        print(f"{entry['mode']:<12}{entry['name']}: {entry['reason']}")
    print(f"excluded: {', '.join(row['name'] for row in data['excluded'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
