"""hooks/vision-line.py run as Claude Code runs it: a payload on stdin, a real git repo.

HOME points at a temporary folder, so ~/.claude's origin (the owner's account) is
planted here and the real fleet config's paths never match."""

import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent / "vision-line.py"


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def repo(home, name, owner, files):
    root = home / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    for rel, text in files.items():
        (root / rel).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "x")
    git(root, "remote", "add", "origin", f"https://github.com/{owner}/{name}.git")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return root


@pytest.fixture
def home(tmp_path):
    repo(tmp_path, ".claude", "me", {})
    return tmp_path


def run(home, cwd, entrypoint="cli"):
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"cwd": str(cwd)}),
                       capture_output=True, text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin", "VISION_LINE_BUDGET_S": "120",
                                                            "CLAUDE_CODE_ENTRYPOINT": entrypoint})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def vision(days_ago):
    d = (date.today() - timedelta(days=days_ago)).isoformat()
    return {"STRATEGY.md": f"# x\n\n## Vision\n\n<!-- vision: author-approved {d} -->\n"}


def test_an_owners_project_with_no_vision_is_told(home):
    out = run(home, repo(home, "app", "me", {}))
    assert out.startswith("VISION: app has no vision yet.") and "/spec-builder" in out


def test_a_behind_vision_is_told_and_a_current_one_is_silent(home):
    out = run(home, repo(home, "old", "ME", vision(31)))  # GitHub accounts ignore case
    assert out.startswith("VISION: old: the vision in STRATEGY.md") and "due a review" in out
    assert run(home, repo(home, "fresh", "me", vision(1))) == ""


def test_a_worktree_speaks_for_its_main_repo(home):
    root = repo(home, "app", "me", {})
    git(root, "worktree", "add", "-q", str(home / "wt"), "-b", "w")
    assert run(home, home / "wt").startswith("VISION: app has no vision yet.")


@pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-py", ""])
def test_an_automated_session_is_silent(home, entrypoint):
    """claude -p (a plan worker) sets sdk-cli; no one there can answer the line."""
    root = repo(home, "app", "me", {})
    assert run(home, root).startswith("VISION: app has no vision yet.")  # the known positive
    assert run(home, root, entrypoint) == ""


def test_the_off_list_silences_one_project_and_the_line_names_the_command(home):
    root = repo(home, "app", "me", {})
    other = repo(home, "other", "me", {})
    out = run(home, root)
    assert out.endswith(f"Only after he says so, run: echo '{root}' >> ~/.gearbox-state/vision-off.txt")  # known positive
    assert "never hand him a command" in out
    (home / ".gearbox-state").mkdir()
    (home / ".gearbox-state" / "vision-off.txt").write_text(f"# not this one\n\n{root}\n")
    assert run(home, root) == ""
    assert run(home, other).startswith("VISION: other has no vision yet.")  # the list is per project


def test_a_client_repo_and_a_plain_folder_are_silent(home):
    assert run(home, repo(home, "theirs", "client", {})) == ""
    (home / "plain").mkdir()
    assert run(home, home / "plain") == ""
