"""The secret scan before a cirun push, with the real gitleaks: the tree under test cannot silence it."""
import secrets
import shutil

import pytest

import cirun_scan
from cirun import St
from cirun_lib import Fail
from cirun_testkit import sh

pytestmark = pytest.mark.skipif(shutil.which("gitleaks") is None, reason="needs gitleaks")
ALLOW_ALL = "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['''.''']\n"


@pytest.fixture
def repo(tmp_path):
    origin, top = tmp_path / "origin.git", tmp_path / "work"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh(tmp_path, "git", "init", "-q", "-b", "main", str(top))
    for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
        sh(top, "git", "config", k, v)
    sh(top, "git", "remote", "add", "origin", str(origin))
    return top


def commit(top, files, push=False):
    for name, text in files.items():
        (top / name).write_text(text)
    sh(top, "git", "add", "-A")
    sh(top, "git", "commit", "-q", "-m", "x")
    if push:
        sh(top, "git", "push", "-q", "origin", "main")


def refused(top):
    st = St()
    st.top, st.sha, st.default = str(top), sh(top, "git", "rev-parse", "HEAD"), "origin/main"
    try:
        cirun_scan.scan(st, False)
    except Fail as e:
        assert (e.code, e.reason) == (75, "secret_in_snapshot"), e.msg
        return e.msg
    return None


def key():
    return "ghp_" + secrets.token_hex(18)


def test_the_scan_finds_a_key_and_passes_a_clean_tree(repo):
    commit(repo, {"a.txt": "one\n"}, push=True)
    commit(repo, {"a.txt": "two\n", "data.bin": "\0\1\2 text \n" * 50})
    assert refused(repo) is None
    commit(repo, {"cfg.py": f"token = '{key()}'\n"})
    assert "origin/main" in (refused(repo) or "")


@pytest.mark.parametrize("silence", [
    {".gitleaks.toml": ALLOW_ALL}, {".gitattributes": "* -diff\n"}, {".gitattributes": "*.py binary\n"}, {}])
def test_the_tree_cannot_silence_the_scan(repo, silence):
    commit(repo, {"a.txt": "one\n"}, push=True)
    commit(repo, {**silence, "cfg.py": f"token = '{key()}'  # gitleaks:allow\n"})
    assert refused(repo)


def test_a_pin_counts_only_from_the_default_branch(repo):
    commit(repo, {"a.txt": "one\n"}, push=True)
    commit(repo, {"cfg.py": f"token = '{key()}'\n", ".gitleaksignore": "cfg.py:github-pat:1\n"})
    assert refused(repo)
    sh(repo, "git", "checkout", "-q", "-b", "other", "origin/main")
    commit(repo, {".gitleaksignore": "cfg.py:github-pat:1\n"})
    sh(repo, "git", "push", "-q", "origin", "other:main")
    sh(repo, "git", "checkout", "-q", "main")
    assert refused(repo) is None


def test_the_rules_of_the_default_branch_still_count(repo):
    commit(repo, {".gitleaks.toml": ALLOW_ALL}, push=True)
    commit(repo, {"cfg.py": f"token = '{key()}'\n"})
    assert refused(repo) is None


def test_a_rule_file_that_reads_another_file_of_the_tree_is_refused(repo):
    commit(repo, {".gitleaks.toml": "[extend]\npath = 'more.toml'\n", "more.toml": ALLOW_ALL}, push=True)
    commit(repo, {"cfg.py": f"token = '{key()}'\n"})
    assert refused(repo)


def merge(top, text, *parents):
    """HEAD becomes a merge of `parents` whose tree holds cfg.py with `text`, a file that no parent has."""
    (top / "cfg.py").write_text(text)
    sh(top, "git", "add", "-A")
    tree = sh(top, "git", "write-tree")
    args = [a for p in parents for a in ("-p", p)]
    sh(top, "git", "update-ref", "HEAD", sh(top, "git", "commit-tree", tree, *args, "-m", "merge"))


@pytest.mark.parametrize("sides", [2, 3])
def test_a_key_that_only_a_merge_commit_holds_is_refused(repo, sides):
    commit(repo, {"a.txt": "one\n"}, push=True)
    names = [f"side{i}" for i in range(sides)]
    for name in names:
        sh(repo, "git", "switch", "-q", "-c", name, "main")
        commit(repo, {f"{name}.txt": "x\n"})
    merge(repo, f"token = '{key()}'\n", *names)
    assert refused(repo)


def test_a_clean_merge_with_a_solved_conflict_passes(repo):
    commit(repo, {"a.txt": "one\n"}, push=True)
    sh(repo, "git", "switch", "-q", "-c", "side")
    commit(repo, {"a.txt": "side\n"})
    sh(repo, "git", "switch", "-q", "main")
    commit(repo, {"a.txt": "main\n"})
    sh(repo, "git", "merge", "side", check=False)
    commit(repo, {"a.txt": "both\n"})
    assert sh(repo, "git", "rev-list", "--merges", "--count", "HEAD") == "1" and refused(repo) is None


def test_a_git_that_cannot_list_the_commits_is_not_a_clean_scan(repo, monkeypatch):
    commit(repo, {"a.txt": "one\n"}, push=True)
    commit(repo, {"a.txt": "two\n"})
    monkeypatch.setattr(cirun_scan, "LOG", "--diff-merges=no-such-word")
    st = St()
    st.top, st.sha, st.default = str(repo), "HEAD", "origin/main"
    with pytest.raises(Fail) as e:
        cirun_scan.scan(st, False)
    assert (e.value.code, e.value.reason) == (75, "scanner_missing")
